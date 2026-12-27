"""Lease-bound artifact-spec refresh with exact rolling-marker migration."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from worker.artifact.upload_errors import DirectUploadError
from worker.upload import marker

if TYPE_CHECKING:
    from worker.upload.task import UploadTask


def _compatible_key(task: UploadTask, name: str, refreshed_key: str) -> str:
    old_key = str(task.artifact_uploads[name].get("storage_key") or "")
    if refreshed_key == old_key:
        return old_key
    if not all((task.workspace_id, task.job_id, task.execution_id, task.lease_id)):
        return ""
    suffix = ".gz" if old_key.endswith(".gz") else ""
    legacy = f"jobs-staging/{task.workspace_id}/{task.job_id}/{task.execution_id}/{name}{suffix}"
    leased = f"jobs-staging/{task.workspace_id}/{task.job_id}/{task.lease_id}/worker/{name}{suffix}"
    return refreshed_key if old_key == legacy and refreshed_key == leased else ""


def apply_refreshed(task: UploadTask, refreshed: dict[str, Any]) -> None:
    """Apply same-lease specs; migrate pending legacy records, retain uploaded refs."""
    marker.validate_upload_specs(task)
    if set(refreshed) != set(task.artifact_uploads):
        raise DirectUploadError("artifact upload refresh names do not match the spool marker")
    checked: dict[str, dict[str, Any]] = {}
    checked_spool = {name: dict(record) for name, record in task.artifact_spool.items()}
    for name, old in task.artifact_uploads.items():
        spec = refreshed[name]
        if not isinstance(spec, dict):
            raise DirectUploadError(f"artifact upload refresh spec is invalid for {name!r}")
        old_key = str(old.get("storage_key") or "")
        new_key = _compatible_key(task, name, str(spec.get("storage_key") or ""))
        if not new_key or not old_key:
            raise DirectUploadError(f"artifact upload refresh storage_key mismatch for {name!r}")
        if not str(spec.get("url") or ""):
            raise DirectUploadError(f"artifact upload refresh URL is missing for {name!r}")
        record = checked_spool.get(name)
        if record is not None and record.get("uploaded"):
            checked[name] = dict(old)
            continue
        checked[name] = dict(spec)
        if record is not None and new_key != old_key:
            record["storage_key"] = new_key
    task.artifact_uploads = checked
    task.artifact_spool = checked_spool
