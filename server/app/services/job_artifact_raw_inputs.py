"""Best-effort restore of evicted job_dir inputs from object storage.

The local job_dir is an evictable cache (EXEC-ARTIFACT-STORE-001): a
completed job's upstream artifacts may be reclaimed by the maintenance
thread. A targeted rerun that falls back to the local code pool (no online
code Worker) then finds its declared inputs missing. This module streams
them back from the instance object store before the node runs. The workflow
worker's ready gate reuses the same per-file restore semantics for
evaluation-time hydration (``restore_from_manifest_row``, #759).

Restore is strictly best-effort: per-file failures are logged and the file
stays missing, so the node errors on the absent input itself — a storage
outage never changes node semantics.
"""

from __future__ import annotations

import gzip
import hashlib
import logging
import os
import shutil
import zlib
from collections.abc import Callable
from pathlib import Path

from server.app.services.job_artifact_names import canonical_downloadable_artifact_name
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.storage_paths import resolve_managed_path

logger = logging.getLogger(__name__)

_CHUNK_BYTES = 1024 * 1024


def restore_missing_inputs(
    store: JobArtifactObjectStore | None,
    *,
    job_id: str,
    job_dir: Path,
    inputs: tuple[str, ...],
) -> None:
    """Re-materialize declared inputs that are missing from the job_dir."""
    if store is None:
        return
    for name in inputs:
        if (job_dir / name).is_file():
            continue
        try:
            _restore_one(store, job_id=job_id, job_dir=job_dir, name=name)
        except Exception:
            # #204 broad-except audit: deliberate per-file best-effort restore
            # (module docstring: "a storage outage never changes node
            # semantics"). One input's failure must neither fail the node nor
            # skip restoring the remaining declared inputs — the node errors
            # on the missing input itself, which is the honest outcome. The
            # outcome space is the mixed storage/DB surface of lookup +
            # stream + manifest read, not a business family; exc_info keeps
            # the per-file root cause visible.
            _log_restore_failure(job_id, name)


#: ``restore_outcome_from_manifest_row`` 的结果空间（#827）：``hash_mismatch``
#: = 字节与清单行不符（重试不会自愈）；``failed`` = 其余失败，调用方可再
#: 探测对象是否存在来区分悬挂行与瞬时故障（``hydration_dangling``）。
#: ``corrupt`` = 对象在但 ``.gz`` 解码失败或被截断（同样不会自愈，codex
#: #884 P2）。
RESTORED = "restored"
HASH_MISMATCH = "hash_mismatch"
CORRUPT = "corrupt"
FAILED = "failed"
_DECODE_ERRORS = (gzip.BadGzipFile, EOFError, zlib.error)


def restore_outcome_from_manifest_row(
    store: JobArtifactObjectStore,
    *,
    job_id: str,
    job_dir: Path,
    name: str,
    row: dict,
    verified_name: Callable[[str], str | None] | None = None,
) -> str:
    """Restore one artifact given its pre-fetched manifest row; return the outcome.

    The ready-gate hydration variant (#759): the caller batch-fetched the
    job's manifest rows in one query instead of paying a ``lookup`` per
    file. Any failure is logged and leaves the file missing (the same
    best-effort semantics as ``restore_missing_inputs``); the outcome tells
    the caller why (#827). When ``verified_name`` is supplied, it is the
    internal name policy for an already verified manifest row, which must
    match the requested name and job; the default keeps the existing policy.
    """
    normalized = (
        verified_name(name) if verified_name is not None else _safe_restore_name(name, job_id)
    )
    if normalized is None:
        return FAILED
    if verified_name is not None and (
        verified_name(str(row.get("name") or "")) != normalized
        or str(row.get("job_id") or "") != job_id
    ):
        return FAILED
    try:
        outcome = _restore_row(store, job_id=job_id, job_dir=job_dir, name=normalized, row=row)
    except Exception as exc:
        # #204 broad-except audit: same deliberate per-file best-effort
        # containment as restore_missing_inputs (module docstring: "a storage
        # outage never changes node semantics"). The outcome space is the
        # mixed storage/DB surface of stream + manifest read, not a business
        # family; the caller decides from the outcome whether the input is
        # still missing (and classifies FAILED further), and exc_info keeps
        # the per-file root cause visible. gzip decode/truncation errors are
        # the object's own bytes being bad — CORRUPT, not transient.
        _log_restore_failure(job_id, name)
        return CORRUPT if isinstance(exc, _DECODE_ERRORS) else FAILED
    return outcome or FAILED


def copy_frozen_inputs(
    store: JobArtifactObjectStore | None,
    *,
    job_id: str,
    source_dir: Path,
    target_dir: Path,
    inputs: tuple[str, ...],
) -> tuple[str, ...]:
    """Copy present inputs read-only and hydrate missing ones only into the target."""
    for name in inputs:
        if not (source_dir / name).is_file():
            continue
        target = resolve_managed_path(
            target_dir, name, allow_missing=True, record_id=job_id, root_kind="job"
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_dir / name, target)
    missing = tuple(name for name in inputs if not (target_dir / name).is_file())
    restore_missing_inputs(store, job_id=job_id, job_dir=target_dir, inputs=missing)
    return tuple(name for name in inputs if not (target_dir / name).is_file())


def _log_restore_failure(job_id: str, name: str) -> None:
    logger.warning(
        "input restore failed for job %s artifact %s; leaving it missing",
        job_id,
        name,
        exc_info=True,
    )


def _safe_restore_name(name: str, job_id: str) -> str | None:
    try:
        return canonical_downloadable_artifact_name(name)
    except ValueError:
        logger.warning("refusing to restore unsafe artifact name %r for job %s", name, job_id)
        return None


def _restore_one(store: JobArtifactObjectStore, *, job_id: str, job_dir: Path, name: str) -> None:
    normalized = _safe_restore_name(name, job_id)
    if normalized is None:
        return
    row = store.lookup(job_id, normalized)
    _restore_row(store, job_id=job_id, job_dir=job_dir, name=normalized, row=row)


def _restore_row(
    store: JobArtifactObjectStore, *, job_id: str, job_dir: Path, name: str, row: dict | None
) -> str | None:
    if row is None:
        return None
    target = resolve_managed_path(
        job_dir, name, allow_missing=True, record_id=job_id, root_kind="job"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    # The temp name must be unique per restore (#1311 family): parallel nodes
    # share the job_dir and can restore the same evicted input concurrently —
    # a fixed ``<name>.part`` let a sibling's open truncate this restore's
    # bytes or its os.replace move a partial file. pid + id(target) is unique
    # across processes and concurrent calls (target is alive for the call).
    tmp = target.with_name(f"{target.name}.{os.getpid()}-{id(target)}.part")
    digest = hashlib.sha256()
    try:
        with store.open_stream(row) as stream, tmp.open("wb") as out:
            while chunk := stream.read(_CHUNK_BYTES):
                digest.update(chunk)
                out.write(chunk)
    except Exception:
        # #204 broad-except audit: cleanup-guard-then-bare-re-raise (#233
        # pattern — clean up broad, classify never). The partial .part file
        # must be reclaimed on ANY failure mode (streaming I/O, decompress,
        # disk full), and the exception keeps propagating with its original
        # type so the per-file caller above can log the true root cause and
        # leave the input missing. Nothing is masked; the raise is bare.
        tmp.unlink(missing_ok=True)
        raise
    expected = str(row.get("content_hash") or "")
    if expected and digest.hexdigest() != expected:
        tmp.unlink(missing_ok=True)
        logger.warning(
            "restored input %s for job %s failed the content-hash check; leaving it missing",
            name,
            job_id,
        )
        return HASH_MISMATCH
    os.replace(tmp, target)
    return RESTORED
