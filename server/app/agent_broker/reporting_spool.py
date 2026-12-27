"""Reporting-result ownership mutations for explicit rerun.

reporting_candidates conservatively discovers active, unmatched and exactly
owned candidates. Rerun may revoke only inside its reset closure and only when
request, lease and node_run all name the same execution and generation,
including request.node_run_id == lease.node_run_id. Claimed work, foreign
identities and running rows without that exact reporting owner stay busy; an
expired active reporting row with any identity drift is busy too, never
silently revocable. The request, lease and historical run are settled in the
caller's job-mutation transaction; heartbeat and result writes then converge on
the same verdict.

Identity-family matrix: artifact refresh, heartbeat, release, claimed-payload
and mark_done apply the same request/lease execution/job/node/node_run/epoch
join. Expired-claim candidates must pass it before any cleanup. finish_lease
remains lease-authoritative; its result entry is fenced by claimed-payload.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from server.app.agent_broker.manifest_trim import MANIFEST_TRIM
from server.app.agent_broker.reporting_candidates import (
    ReportingLeaseState as ReportingLeaseState,
)
from server.app.agent_broker.reporting_candidates import read_reporting_lease_states
from server.app.db.rowmap import utc_datetime


class ReportingSpoolConflict(ValueError):
    pass


def reject_blocked_execution(
    conn: Any, job_id: str, now: datetime, *, reject_running_nodes: bool
) -> None:
    active_lease = conn.execute(
        "select 1 from executor_leases"
        " where job_id=%s and status='active' and expires_at>%s limit 1",
        (job_id, utc_datetime(now)),
    ).fetchone()
    if active_lease is not None:
        raise ReportingSpoolConflict("Job has an active executor lease")
    if reject_running_nodes:
        running_node = conn.execute(
            "select 1 from job_nodes where job_id=%s and status='running' limit 1",
            (job_id,),
        ).fetchone()
        if running_node is not None:
            raise ReportingSpoolConflict("Job has running nodes")


def guard_execution_for_mutation(
    conn: Any,
    job_id: str,
    now: datetime,
    *,
    reject_running_nodes: bool,
    revoke_reporting_nodes: set[str] | frozenset[str] | None,
) -> None:
    if revoke_reporting_nodes is None:
        reject_blocked_execution(conn, job_id, now, reject_running_nodes=reject_running_nodes)
        return
    revoke_reporting_spools_for_rerun(
        conn,
        job_id,
        revoke_reporting_nodes,
        now,
        reject_running_nodes=reject_running_nodes,
    )


def revoke_reporting_spools_for_rerun(
    conn: Any,
    job_id: str,
    node_keys: set[str] | frozenset[str],
    now: datetime,
    *,
    reject_running_nodes: bool,
) -> None:
    """Revoke exactly the reset closure's reporting owners, or raise busy."""
    states = read_reporting_lease_states(conn, [job_id], now)
    if any(
        state.reporting_active
        and (state.node_key in node_keys or state.request_node_key in node_keys)
        and not state.reporting_owned
        for state in states
    ):
        raise ReportingSpoolConflict(
            "Active reporting spool lease identity drift inside rerun spool scope"
        )
    revoked = [state for state in states if state.reporting_owned and state.node_key in node_keys]
    revoked_ids = {state.lease_id for state in revoked}
    if any(state.unexpired and state.lease_id not in revoked_ids for state in states):
        raise ReportingSpoolConflict("Job has an active executor lease outside rerun spool scope")
    if reject_running_nodes:
        running = conn.execute(
            "select node_key, execution_generation from job_nodes"
            " where job_id=%s and status='running'",
            (job_id,),
        ).fetchall()
        reporting_rows = {(state.node_key, state.execution_generation) for state in revoked}
        if any(
            (str(row["node_key"]), int(row["execution_generation"])) not in reporting_rows
            for row in running
        ):
            raise ReportingSpoolConflict("Job has running nodes outside rerun spool scope")
    for state in sorted(revoked, key=lambda item: item.execution_id):
        request = conn.execute(
            "update agent_execution_requests set state='cancelled',"
            " finished_at=current_timestamp, manifest_json="
            + MANIFEST_TRIM
            + " where execution_id=%s and lease_id=%s and state='reporting'"
            " and job_id=%s and node_key=%s and node_run_id=%s and execution_generation=%s",
            (
                state.execution_id,
                state.lease_id,
                job_id,
                state.node_key,
                state.node_run_id,
                state.execution_generation,
            ),
        )
        lease = conn.execute(
            "update executor_leases set status='released'"
            " where id=%s and execution_id=%s and job_id=%s and node_key=%s"
            " and status='active' and execution_generation=%s",
            (
                state.lease_id,
                state.execution_id,
                job_id,
                state.node_key,
                state.execution_generation,
            ),
        )
        run = conn.execute(
            "update node_runs set status='cancelled', exit_code=130,"
            " error_message='Execution ownership revoked by rerun',"
            " finished_at=current_timestamp"
            " where id=%s and job_id=%s and node_key=%s and status='running'"
            " and execution_generation=%s",
            (
                state.node_run_id,
                job_id,
                state.node_key,
                state.execution_generation,
            ),
        )
        if request.rowcount != 1 or lease.rowcount != 1 or run.rowcount != 1:
            raise ReportingSpoolConflict("Reporting spool ownership changed during rerun")
