"""Atomic acceptance validity for ordinary async batch creation and resets."""

from __future__ import annotations

import json
from typing import Any

from server.app.jobs.queries.studio_agent_run_acceptances import (
    _request_id,
    record_studio_agent_run_acceptance_tx,
)
from server.app.services.job_errors import ConflictError


def _json_documents_equal(left: Any, right: Any) -> bool:
    try:
        canonical = [
            json.dumps(
                json.loads(value),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            for value in (left, right)
        ]
    except (TypeError, ValueError, RecursionError):
        return False
    return canonical[0] == canonical[1]


def _acceptable(row: dict[str, Any] | None, spec_json: str) -> bool:
    if row is None or row["status"] in ("failed", "cancelled"):
        return False
    if row["status"] == "completed":
        with_job_count = row.get("jobs_created")
        if with_job_count is not None and int(with_job_count) > int(row.get("job_count") or 0):
            return False
    return _json_documents_equal(row["target_spec_json"], spec_json)


def record_studio_agent_async_acceptance_tx(
    conn: Any, created_by: str, run_id: str, spec_json: str
) -> None:
    row = conn.execute(
        "select b.*, (select count(*) from jobs where run_id=b.run_id) as job_count"
        " from run_batches b where b.run_id=%s",
        (run_id,),
    ).fetchone()
    if _acceptable(row, spec_json):
        record_studio_agent_run_acceptance_tx(conn, created_by, run_id)


def assert_studio_agent_async_acceptable(
    job_db: Any, created_by: str, run_id: str, spec_json: str
) -> None:
    if not _request_id(created_by):
        return
    with job_db.read() as conn:
        row = conn.execute(
            "select b.*, (select count(*) from jobs where run_id=b.run_id) as job_count"
            " from run_batches b where b.run_id=%s",
            (run_id,),
        ).fetchone()
    if not _acceptable(row, spec_json):
        raise ConflictError("Run batch acceptance is not valid for this submission")
