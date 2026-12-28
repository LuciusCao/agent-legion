"""Read-only reporting request/lease candidacy for execution mutations.

Candidate discovery is the conservative union of scoped active leases and
scoped reporting requests. Reliable links use request.lease_id or
request.execution_id; a shared non-NULL node_run_id only discovers an uncertain
candidate. An unmatched reporting request remains an explicit candidate even
when its run has settled; only an exactly matching released request/lease/run
identity, including the run's job/node/generation, proves ordinary completion.
A lease-only row with a settled run retains ordinary lease blocking, while an
unresolved running run remains an uncertain candidate. Exact ownership is a
separate layer requiring a running run and every request/lease/run identity and
generation to match.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from server.app.agent_broker.reporting_candidate_sql import REPORTING_CANDIDATES_SQL
from server.app.db.rowmap import utc_datetime


@dataclass(frozen=True)
class ReportingLeaseState:
    job_id: str
    node_key: str
    request_job_id: str
    request_node_key: str
    execution_id: str
    lease_id: str
    node_run_id: int
    execution_generation: int
    unexpired: bool
    reporting_active: bool
    reporting_unmatched: bool
    reporting_owned: bool


def read_reporting_lease_states(
    conn: Any, job_ids: list[str], now: datetime
) -> list[ReportingLeaseState]:
    if not job_ids:
        return []
    scoped_jobs = sorted(set(job_ids))
    rows = conn.execute(
        REPORTING_CANDIDATES_SQL,
        (scoped_jobs, scoped_jobs, utc_datetime(now)),
    ).fetchall()
    return [
        ReportingLeaseState(
            job_id=str(row["job_id"]),
            node_key=str(row["node_key"]),
            request_job_id=str(row["request_job_id"]),
            request_node_key=str(row["request_node_key"]),
            execution_id=str(row["execution_id"]),
            lease_id=str(row["lease_id"]),
            node_run_id=int(row["node_run_id"]),
            execution_generation=int(row["execution_generation"]),
            unexpired=bool(row["unexpired"]),
            reporting_active=bool(row["reporting_active"]),
            reporting_unmatched=bool(row["reporting_unmatched"]),
            reporting_owned=bool(row["reporting_owned"]),
        )
        for row in rows
    ]
