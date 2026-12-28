"""Complete identity and artifact-spec revalidation for marker-v2 takeover."""

from __future__ import annotations

from pathlib import Path
from typing import Any, NoReturn

from worker.upload.identity import claim_task_identity
from worker.upload.queue import PendingUploadExists, UploadTask


def _refuse(execution_dir: Path, reason: str) -> NoReturn:
    raise PendingUploadExists(f"stale upload marker cannot be taken over: {reason}")


def validate_v2_takeover(
    execution_dir: Path, payload: dict[str, Any], claim: dict[str, Any]
) -> None:
    try:
        task = UploadTask.from_json(payload, execution_dir.parent)
    except (KeyError, TypeError, ValueError) as exc:
        _refuse(execution_dir, f"marker identity is unreadable ({type(exc).__name__})")
    identity = claim_task_identity(claim)
    expected = {
        "execution_id": str(claim.get("execution_id") or ""),
        "node_key": str(claim.get("node_key") or ""),
        **identity,
    }
    actual = {
        "execution_id": task.execution_id,
        "node_key": task.node_key,
        "job_id": task.job_id,
        "workspace_id": task.workspace_id,
        "execution_generation": task.execution_generation,
    }
    identity_keys = ("execution_id", "node_key", "job_id", "workspace_id")
    if any(actual[key] != expected[key] for key in identity_keys) or (
        task.execution_generation > identity["execution_generation"]
    ):
        _refuse(execution_dir, "marker identity does not match the incoming claim")
    for name, spec in task.artifact_uploads.items():
        record = task.artifact_spool.get(name)
        if record is None or record["storage_key"] != str((spec or {}).get("storage_key") or ""):
            _refuse(execution_dir, "marker artifact specs do not match its spool records")
