"""Prepared-result transfer with a Worker-owned persistent direct-upload spool."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from worker._retry import run_with_retry
from worker.artifact.upload_errors import DirectUploadError, DirectUploadUnavailable
from worker.host.errors import HOST_UNAVAILABLE_ERRORS
from worker.host.transfer import HostRequestError
from worker.upload import marker
from worker.upload import refresh as upload_refresh
from worker.upload.control import BulkOutcome, CombinedStop
from worker.upload.prepare import failed_metadata
from worker.upload.result_manifest import finalize_result_metadata

if TYPE_CHECKING:
    from worker.upload.queue import UploadQueue
    from worker.upload.task import UploadTask


class _RefreshAuthLost(RuntimeError):
    pass


class _RefreshUnsupported(RuntimeError):
    pass


def transfer_prepared(
    queue: UploadQueue,
    task: UploadTask,
    metadata: dict[str, Any],
    archive: Path,
    outputs: list[str],
) -> BulkOutcome:
    from worker.upload import queue as queue_module

    direct = task.is_direct_upload(outputs)
    uploaded: dict[str, Any] = marker.completed_refs(task) if direct else {}
    refresh = direct
    backoff = queue_module._RETRY_BASE_SECONDS
    for name in outputs:
        while name not in uploaded:
            if queue._condemned_before_bulk(task):
                return "lost"
            if queue._stop.is_set():
                return "aborted"
            ref: dict[str, Any] | str | None
            try:
                if direct:
                    marker.validate_upload_specs(task)
                    spec = task.artifact_uploads[name]
                    if isinstance(spec, Mapping) and (refresh or not str(spec.get("url") or "")):
                        _refresh(queue, task)
                        refresh = False
                    if queue._condemned_before_bulk(task):
                        return "lost"
                    marker.begin_attempt(task, name)
                    queue._persist_task(task)
                    ref = _upload_direct(queue, task, name)
                else:
                    ref = _upload_legacy(queue, task, name)
            except _RefreshAuthLost:
                return "aborted"
            except (_RefreshUnsupported, DirectUploadUnavailable) as exc:
                print(f"direct upload spooled for {task.execution_id}: {exc}", flush=True)
                queue._status.set_phase(task.execution_id, "spooling")
                refresh = True
                if CombinedStop(queue._stop, task.ownership_lost).wait(backoff):
                    return "lost" if task.ownership_lost.is_set() else "aborted"
                backoff = min(backoff * 2, queue_module._RETRY_CAP_SECONDS)
                continue
            except (DirectUploadError, HostRequestError) as exc:
                if queue._condemned_before_bulk(task):
                    return "lost"
                print(f"artifact upload rejected for {task.execution_id}: {exc}", flush=True)
                metadata = failed_metadata(task, str(exc))
                uploaded = {}
                return _finalize(task, metadata, archive, uploaded)
            if queue._condemned_before_bulk(task):
                return "lost"
            if ref is None:
                return "lost" if task.ownership_lost.is_set() else "aborted"
            uploaded[name] = ref
            if direct:
                assert isinstance(ref, dict)
                marker.record_uploaded(task, name, ref)
                queue._persist_task(task)
            backoff = queue_module._RETRY_BASE_SECONDS
    return _finalize(task, metadata, archive, uploaded)


def _finalize(
    task: UploadTask, metadata: dict[str, Any], archive: Path, uploaded: dict[str, Any]
) -> BulkOutcome:
    metadata["output_artifacts"] = uploaded
    metadata, archive = finalize_result_metadata(task, metadata, archive)
    task.prepared_metadata = metadata
    task.prepared_archive = archive
    return "ready"


def _refresh(queue: UploadQueue, task: UploadTask) -> None:
    try:
        status, specs = queue._client.refresh_artifact_uploads(task.execution_id, task.lease_id)
    except HOST_UNAVAILABLE_ERRORS as exc:
        raise DirectUploadUnavailable(
            f"artifact upload refresh failed: {type(exc).__name__}"
        ) from exc
    if status == 409:
        task.ownership_lost.set()
        return
    if status == 401:
        raise _RefreshAuthLost(task.execution_id)
    if status in (204, 404, 405):
        raise _RefreshUnsupported(task.execution_id)
    if status >= 500 or status in (408, 425, 429):
        raise DirectUploadUnavailable(f"artifact upload refresh failed: HTTP {status}")
    if status != 200:
        raise DirectUploadError(f"artifact upload refresh failed: HTTP {status}")
    if not specs:
        raise _RefreshUnsupported(task.execution_id)
    upload_refresh.apply_refreshed(task, specs)


def _upload_direct(queue: UploadQueue, task: UploadTask, name: str) -> dict[str, Any] | None:
    from worker.upload import queue as queue_module

    path = task.execution_dir / "job" / PurePosixPath(name)

    def prepared(content_hash: str, size_bytes: int) -> None:
        marker.record_prepared(task, name, content_hash, size_bytes)
        queue._persist_task(task)

    return queue_module.upload_artifact_direct(
        path,
        task.artifact_uploads[name],
        stop=CombinedStop(queue._stop, task.ownership_lost),
        on_prepared=prepared,
    )


def _upload_legacy(queue: UploadQueue, task: UploadTask, name: str) -> str | None:
    from worker.upload import queue as queue_module

    path = task.execution_dir / "job" / PurePosixPath(name)

    def retry_log(exc: BaseException, _backoff: float) -> None:
        print(f"artifact upload retry for {path.name}: {exc}", flush=True)

    client = queue._client
    return run_with_retry(
        lambda: (
            client.upload_artifact(path, stop=CombinedStop(queue._stop, task.ownership_lost))
            if hasattr(client, "upload_artifact") and _accepts_stop(client)
            else client.upload_artifact(path)
        ),
        retriable=(RuntimeError,),
        terminal=(HostRequestError,),
        base_seconds=queue_module._RETRY_BASE_SECONDS,
        cap_seconds=queue_module._RETRY_CAP_SECONDS,
        stop=CombinedStop(queue._stop, task.ownership_lost),
        on_retry=retry_log,
    )


def _accepts_stop(client: Any) -> bool:
    from worker.host.transfer import TransferOperations

    return isinstance(client, TransferOperations)
