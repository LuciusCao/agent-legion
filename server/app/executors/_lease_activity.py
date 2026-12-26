"""Read-only active-lease projections for execution services."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING

from server.app.agent_broker.reporting_spool import (
    ReportingLeaseState,
    read_reporting_lease_states,
)
from server.app.db.transaction import read_connection
from server.app.executors._lease_transactions import database_timestamp
from server.app.jobs.queries.job_bulk_sql import id_chunks

if TYPE_CHECKING:
    from server.app.executors.leases import ExecutorLeaseRepository


def active_lease_node_keys_for_jobs(
    repo: ExecutorLeaseRepository, job_ids: Sequence[str], now: datetime
) -> set[tuple[str, str]]:
    busy: set[tuple[str, str]] = set()
    for chunk in id_chunks(job_ids):
        placeholders = ",".join("%s" for _ in chunk)
        with read_connection(repo.path) as conn:
            rows = conn.execute(
                f"select job_id, node_key from executor_leases"
                f" where job_id in ({placeholders}) and status='active' and expires_at>%s",
                (*chunk, database_timestamp(now)),
            ).fetchall()
        busy.update((str(row["job_id"]), str(row["node_key"])) for row in rows)
    return busy


def reporting_lease_states_for_jobs(
    repo: ExecutorLeaseRepository, job_ids: Sequence[str], now: datetime
) -> list[ReportingLeaseState]:
    states: list[ReportingLeaseState] = []
    for chunk in id_chunks(job_ids):
        with read_connection(repo.path) as conn:
            states.extend(read_reporting_lease_states(conn, list(chunk), now))
    return states
