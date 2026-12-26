"""Worker-side ownership revocation and v2-spool takeover matrix (#1695 Build C)."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from tests.workers.upload_queue_testlib import _execution_dir, _queue, _task
from worker.execution.ownership import write_owner_marker
from worker.execution.pending import refuse_if_pending_upload
from worker.upload.cleanup import drop_marker
from worker.upload.constants import PENDING_FILENAME
from worker.upload.direct_spool import transfer_prepared
from worker.upload.handoff import UploadHandoff
from worker.upload.queue import PendingUploadExists, UploadTask

pytestmark = pytest.mark.no_db


def _claim(lease_id: str = "lease-new", generation: int = 3) -> dict:
    return {
        "execution_id": "exec-1",
        "lease_id": lease_id,
        "job_id": "job-1",
        "workspace_id": "ws-1",
        "node_key": "node_a",
        "execution_generation": generation,
    }


def _v2_task(work_root: Path, *, lease_id: str = "lease-old", generation: int = 2) -> UploadTask:
    task = _task(
        work_root,
        lease_id=lease_id,
        execution_generation=generation,
        artifact_uploads={"output.json": {"storage_key": "jobs-staging/ws/job/exec/output.json"}},
        artifact_spool={
            "output.json": {
                "name": "output.json",
                "storage_key": "jobs-staging/ws/job/exec/output.json",
                "size_bytes": 2,
                "sha256": "a" * 64,
                "spooled_at": "2026-01-01T00:00:00+00:00",
                "attempt": 1,
                "uploaded": False,
            }
        },
    )
    execution_dir = work_root / "exec-1"
    execution_dir.mkdir(parents=True, exist_ok=True)
    (execution_dir / PENDING_FILENAME).write_text(
        json.dumps(task.to_json(), ensure_ascii=False), encoding="utf-8"
    )
    return task


def test_v2_marker_takeover_rechecks_identity_generation_and_specs(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    _v2_task(work_root)

    refuse_if_pending_upload(work_root / "exec-1", _claim(generation=3))
    refuse_if_pending_upload(work_root / "exec-1", _claim(generation=2))


def test_v2_marker_from_newer_generation_cannot_be_taken_over(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    _v2_task(work_root, generation=4)
    marker = work_root / "exec-1" / PENDING_FILENAME
    before = marker.read_bytes()

    with pytest.raises(PendingUploadExists, match="identity"):
        refuse_if_pending_upload(work_root / "exec-1", _claim(generation=3))

    assert marker.read_bytes() == before


def test_v2_marker_spec_drift_cannot_be_taken_over(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    task = _v2_task(work_root)
    payload = task.to_json()
    payload["artifact_spool"][0]["storage_key"] = "jobs-staging/ws/job/exec/other.json"
    marker = work_root / "exec-1" / PENDING_FILENAME
    marker.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(PendingUploadExists, match="specs"):
        refuse_if_pending_upload(work_root / "exec-1", _claim())

    assert json.loads(marker.read_text(encoding="utf-8"))["artifact_spool"][0][
        "storage_key"
    ].endswith("other.json")


def test_successful_put_still_loses_before_uploaded_ref_or_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_root = tmp_path / "work"
    _execution_dir(work_root)
    task = _task(
        work_root,
        artifact_uploads={"output.json": {"url": "https://x", "storage_key": "k"}},
    )
    client = _queue_client_with_refresh()
    queue = _queue(client)

    def put_then_lose(*args: object, **kwargs: object) -> dict:
        task.ownership_lost.set()
        return {"storage_key": "k", "size_bytes": 2, "content_hash": "a" * 64}

    monkeypatch.setattr("worker.upload.queue.upload_artifact_direct", put_then_lose)
    outcome = transfer_prepared(
        queue,
        task,
        {},
        work_root / "exec-1" / "result.tar.gz",
        ["output.json"],
    )

    assert outcome == "lost"
    assert not task.artifact_spool["output.json"]["uploaded"]
    assert task.prepared_metadata is None
    assert client.reports == []
    queue.shutdown()


def _queue_client_with_refresh():
    from tests.workers.upload_queue_testlib import QueueFakeClient

    client = QueueFakeClient()
    client.refresh_artifact_uploads = lambda execution_id, lease_id: (
        200,
        {"output.json": {"url": "https://x", "storage_key": "k"}},
    )
    return client


def test_handoff_rechecks_generation_before_releasing_directory(tmp_path: Path) -> None:
    handoff = UploadHandoff()
    prior = _task(tmp_path, lease_id="lease-new", execution_generation=1)
    handoff.begin(prior)
    handed_off: list[bool] = []
    waiter = threading.Thread(
        target=lambda: handed_off.append(
            handoff.wait_for_prior("exec-1", "lease-new", threading.Event(), None, 2)
        ),
        daemon=True,
    )
    waiter.start()
    try:
        assert prior.ownership_lost.wait(2)
    finally:
        assert handoff.start_finalize(prior)
        handoff.complete_finalize(prior)
    waiter.join(timeout=2)

    assert not waiter.is_alive()
    assert handed_off == [True]
    assert handoff.depth == 0


def test_delayed_old_cleanup_preserves_new_lease_marker_and_bytes(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    old = _v2_task(work_root, lease_id="lease-old", generation=1)
    new = _task(
        work_root,
        lease_id="lease-new",
        execution_generation=2,
        artifact_uploads={"output.json": {"storage_key": "new-key"}},
    )
    payload = new.to_json()
    marker = work_root / "exec-1" / PENDING_FILENAME
    marker.write_text(json.dumps(payload), encoding="utf-8")
    write_owner_marker(work_root / "exec-1", _claim(generation=2))
    output = work_root / "exec-1" / "job" / "output.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("new generation", encoding="utf-8")

    assert not drop_marker(old, "lost")

    assert json.loads(marker.read_text(encoding="utf-8"))["lease_id"] == "lease-new"
    assert output.read_text(encoding="utf-8") == "new generation"


def test_unreadable_restart_marker_retains_bytes_and_backpressure(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    execution_dir = work_root / "exec-1"
    execution_dir.mkdir(parents=True)
    (execution_dir / PENDING_FILENAME).write_text("truncated", encoding="utf-8")
    queue = _queue(_queue_client_with_refresh())

    queue._spool.rebuild(work_root)

    assert queue.spool_backpressure(work_root, max_bytes=1, min_free_bytes=0)
    assert (execution_dir / PENDING_FILENAME).is_file()
    queue.shutdown()


@pytest.mark.parametrize(
    "outputs",
    [
        None,
        {"output.json": "nested"},
        "output.json",
        [42],
        ["/absolute/output.json"],
        ["../escape.json"],
        ["output.json", {}],
        "missing",
    ],
    ids=["null", "object", "string", "non-string-entry", "absolute", "parent", "mixed", "missing"],
)
def test_malformed_v2_outputs_preserve_marker_and_unknown_backpressure(
    tmp_path: Path, outputs: object
) -> None:
    work_root = tmp_path / "work"
    task = _v2_task(work_root)
    payload = task.to_json()
    if outputs == "missing":
        payload.pop("expected_outputs")
    else:
        payload["expected_outputs"] = outputs
    marker = work_root / "exec-1" / PENDING_FILENAME
    marker.write_text(json.dumps(payload), encoding="utf-8")
    queue = _queue(_queue_client_with_refresh())

    assert queue.restore(work_root) == 0

    assert marker.is_file()
    assert queue.spool_backpressure(work_root, max_bytes=1, min_free_bytes=0)
    assert queue._client.reports == []
    queue.shutdown()


@pytest.mark.parametrize("body", ["[]", "null", '"text"'])
def test_non_object_marker_json_is_preserved_with_backpressure(tmp_path: Path, body: str) -> None:
    work_root = tmp_path / "work"
    execution_dir = work_root / "exec-1"
    execution_dir.mkdir(parents=True)
    marker = execution_dir / PENDING_FILENAME
    marker.write_text(body, encoding="utf-8")
    queue = _queue(_queue_client_with_refresh())

    assert queue.restore(work_root) == 0

    assert marker.is_file()
    assert queue.spool_backpressure(work_root, max_bytes=1, min_free_bytes=0)
    queue.shutdown()


def test_live_unsafe_output_path_preserves_unknown_backpressure(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    task = _v2_task(work_root)
    task.expected_outputs = ("../escape.json",)
    queue = _queue(_queue_client_with_refresh())

    queue._spool.update(task)

    assert queue.spool_backpressure(work_root, max_bytes=1, min_free_bytes=0)
    queue.shutdown()
