"""Verified private staging for memo-hit outputs before the publication gate.

Internal verified-manifest names allow declared hidden segments without
relaxing the public artifact download/serve whitelist.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from server.app.agent_control.completion_preflight import find_landing_conflict
from server.app.db.transaction import read_connection
from server.app.executors.models import LeaseClaimRequest, MemoHitTargetUnavailable
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.job_artifact_raw_inputs import RESTORED, restore_outcome_from_manifest_row
from server.app.storage_paths import resolve_job_dir, resolve_managed_path
from server.app.workflows.validation_view import safe_relative

if TYPE_CHECKING:
    from server.app.executors.leases import ExecutorLeaseRepository


def normalize_verified_restore_name(name: str) -> str | None:
    """Internal verified-manifest names; independent of the public serve whitelist."""
    normalized = safe_relative(name) if name and "\\" not in name else None
    if normalized is None or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
        return None
    parts = normalized.split("/")
    reserved = any(
        part.startswith((".memo-hit-", ".memo-lookup-", ".result-staging-", ".promote-rollback-"))
        or part in {".trash", ".rollback", ".v"}
        for part in parts
    )
    return None if normalized == "." or "runs" in parts or reserved else normalized


@dataclass(frozen=True)
class MemoHitLocalStaging:
    directory: tempfile.TemporaryDirectory[str]
    moves: tuple[tuple[str, str], ...]

    def close(self) -> None:
        self.directory.cleanup()


def _target_job_dir(repo: ExecutorLeaseRepository, job_id: str) -> Path:
    if repo.job_db is not None:
        job = repo.job_db.get_job(job_id)
    else:
        with read_connection(repo.path) as conn:
            job = conn.execute("select id, storage_dir from jobs where id=%s", (job_id,)).fetchone()
    if job is None:
        raise ValueError("memo hit target job is unavailable")
    return resolve_job_dir(job, repo.data_dir / "jobs")


def stage_memo_hit_local_outputs(
    repo: ExecutorLeaseRepository,
    request: LeaseClaimRequest,
    rows: tuple[dict[str, Any], ...],
    storage: Any,
) -> MemoHitLocalStaging:
    """Download and verify every output before any publication lock is taken."""
    directory: tempfile.TemporaryDirectory[str] | None = None
    try:
        job_dir = _target_job_dir(repo, request.job_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        directory = tempfile.TemporaryDirectory(
            prefix=".memo-hit-", dir=job_dir, ignore_cleanup_errors=True
        )
        root = Path(directory.name)
        names = [normalize_verified_restore_name(str(row["name"])) or "" for row in rows]
        if "" in names or len(set(names)) != len(names):
            raise ValueError("memo hit outputs contain duplicate normalized names")
        moves = [
            (
                resolve_managed_path(
                    job_dir, name, allow_missing=True, record_id=request.job_id, root_kind="job"
                ),
                resolve_managed_path(
                    root, name, allow_missing=True, record_id=request.job_id, root_kind="job"
                ),
            )
            for name in names
        ]
        conflict = find_landing_conflict(
            job_dir=job_dir,
            view_dir=root,
            staged_moves=moves,
            remote_landing_names=(),
        )
        if conflict is not None:
            raise ValueError(conflict.full_message())
        store = JobArtifactObjectStore(repo.job_db or repo.path, storage)
        for name, row in zip(names, rows, strict=True):
            outcome = restore_outcome_from_manifest_row(
                store,
                job_id=request.job_id,
                job_dir=root,
                name=name,
                row=row,
                verified_name=normalize_verified_restore_name,
            )
            if outcome != RESTORED:
                raise ValueError(f"memo hit local restore failed for {name}: {outcome}")
        assert directory is not None
        return MemoHitLocalStaging(
            directory,
            tuple((str(target), str(source)) for target, source in moves),
        )
    except Exception as exc:
        # #204 broad-except audit: no publication transaction or lock exists at
        # this boundary. Storage, path and filesystem failures are therefore a
        # definite pre-publication rejection; cleanup precedes the typed defer.
        if directory is not None:
            directory.cleanup()
        raise MemoHitTargetUnavailable("memo hit local staging failed") from exc
    except BaseException:
        # #204 broad-except audit: process-control exceptions also require
        # temporary-file cleanup; the original interruption is never converted
        # into a memo verdict and continues unchanged to the caller.
        if directory is not None:
            directory.cleanup()
        raise
