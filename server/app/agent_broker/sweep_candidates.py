"""Request-row revalidation after expired-claim sweep job locks."""

from __future__ import annotations

from datetime import datetime
from typing import Any


def lock_current_candidates(
    conn: Any, candidates: list[dict[str, Any]], cutoff: datetime
) -> list[dict[str, Any]]:
    """Lock in execution-id order and discard rows that changed since scanning."""
    if not candidates:
        return []
    locked = conn.execute(
        "select r.* from agent_execution_requests r"
        " where r.execution_id = any(%s) and r.state in ('claimed', 'reporting')"
        " and r.heartbeat_at<%s"
        " and exists (select 1 from executor_leases l join node_runs nr on nr.id=l.node_run_id and nr.job_id=r.job_id"
        " and nr.node_key=r.node_key and nr.execution_generation=r.execution_generation where l.id = r.lease_id and l.execution_id=r.execution_id and l.job_id=r.job_id and l.node_key=r.node_key"
        " and l.node_run_id=r.node_run_id and l.execution_generation=r.execution_generation)"
        " order by r.execution_id for update skip locked",
        ([str(row["execution_id"]) for row in candidates], cutoff),
    ).fetchall()
    by_execution = {str(row["execution_id"]): row for row in locked}
    return [
        by_execution[str(row["execution_id"])]
        for row in candidates
        if str(row["execution_id"]) in by_execution
    ]
