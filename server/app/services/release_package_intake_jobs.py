"""Frozen job-record constructors for immutable release package intake."""

from __future__ import annotations

import uuid
from typing import Any


def frozen_job_record(job: dict[str, Any], seq: int, job_id: str) -> dict[str, Any]:
    return {
        "id": uuid.uuid4().hex,
        "seq": seq,
        "job_id": job_id,
        "source_id": str(job.get("source_id") or ""),
        "workflow_revision_id": str(job.get("workflow_revision_id") or ""),
        "workflow_definition_hash": str(job.get("workflow_definition_hash") or ""),
        "workflow_snapshot_json": str(job.get("workflow_definition_snapshot_json") or ""),
        "job_snapshot": dict(job),
        "status": "pending",
        "reason_code": None,
        "message": None,
    }


def failed_frozen_job_record(seq: int, job_id: str, reason: str, message: str) -> dict[str, Any]:
    return {
        "id": uuid.uuid4().hex,
        "seq": seq,
        "job_id": job_id,
        "source_id": "",
        "workflow_revision_id": "",
        "workflow_definition_hash": "",
        "workflow_snapshot_json": "",
        "job_snapshot": {},
        "status": "failed",
        "reason_code": reason,
        "message": message,
    }
