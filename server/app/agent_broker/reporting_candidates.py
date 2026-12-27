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
        """
        with candidates as (
            select l.job_id, l.node_key, l.execution_id, l.id as lease_id,
                   l.node_run_id, l.execution_generation, l.expires_at,
                   r.job_id as request_job_id, r.node_key as request_node_key,
                   r.execution_id as request_execution_id, r.lease_id as request_lease_id,
                   r.node_run_id as request_node_run_id,
                   r.execution_generation as request_generation, r.state, nr.status as run_status,
                   nr.job_id as run_job_id, nr.node_key as run_node_key,
                   nr.execution_generation as run_generation,
                   (r.node_run_id=l.node_run_id and nr.job_id=l.job_id
                    and nr.node_key=l.node_key
                    and nr.execution_generation=l.execution_generation) as run_identity_matches
            from executor_leases l
            left join agent_execution_requests r
              on l.id=r.lease_id or l.execution_id=r.execution_id
              or (r.node_run_id is not null and r.node_run_id=l.node_run_id)
            left join node_runs nr on nr.id=l.node_run_id
            where l.status='active' and (l.job_id = any(%s) or r.job_id = any(%s))
            union
            select l.job_id, l.node_key, l.execution_id, l.id as lease_id,
                   l.node_run_id, l.execution_generation, l.expires_at,
                   r.job_id as request_job_id, r.node_key as request_node_key,
                   r.execution_id as request_execution_id, r.lease_id as request_lease_id,
                   r.node_run_id as request_node_run_id,
                   r.execution_generation as request_generation, r.state, nr.status as run_status,
                   nr.job_id as run_job_id, nr.node_key as run_node_key,
                   nr.execution_generation as run_generation,
                   (r.node_run_id=l.node_run_id and nr.job_id=l.job_id
                    and nr.node_key=l.node_key
                    and nr.execution_generation=l.execution_generation) as run_identity_matches
            from agent_execution_requests r
            left join executor_leases l
              on (l.id=r.lease_id or l.execution_id=r.execution_id
                  or (r.node_run_id is not null and r.node_run_id=l.node_run_id))
              and l.status='active'
            left join node_runs nr on nr.id=coalesce(l.node_run_id, r.node_run_id)
            where r.state='reporting' and (r.job_id = any(%s) or l.job_id = any(%s))
              and (l.id is not null or nr.status='running' or not exists (
                select 1 from executor_leases finished
                join node_runs finished_run on finished_run.id=finished.node_run_id
                  and finished_run.job_id=r.job_id and finished_run.node_key=r.node_key
                  and finished_run.execution_generation=r.execution_generation
                where finished.id=r.lease_id and finished.status='released'
                  and finished.execution_id=r.execution_id and finished.job_id=r.job_id
                  and finished.node_key=r.node_key and finished.node_run_id=r.node_run_id
                  and finished.execution_generation=r.execution_generation
              ))
        )
        select coalesce(job_id, request_job_id) as job_id,
               coalesce(node_key, request_node_key) as node_key,
               coalesce(execution_id, request_execution_id) as execution_id,
               coalesce(lease_id, '') as lease_id,
               coalesce(node_run_id, request_node_run_id, 0) as node_run_id,
               coalesce(execution_generation, request_generation, 0)
                 as execution_generation,
               coalesce(request_job_id, '') as request_job_id,
               coalesce(request_node_key, '') as request_node_key,
               coalesce(expires_at > %s, false) as unexpired,
               coalesce(state='reporting'
                or (state is null and run_status='running'), false) as reporting_active,
               coalesce((state='reporting' or (state is null and run_status='running'))
                and (lease_id is null or not coalesce(run_identity_matches, false) or (
                  (request_lease_id is null or request_lease_id<>lease_id)
                  and (request_execution_id is null or request_execution_id<>execution_id)
                )), false) as reporting_unmatched,
               coalesce(state='reporting' and run_status='running'
                and request_lease_id=lease_id
                and request_execution_id=execution_id and request_job_id=job_id
                and request_node_key=node_key and run_identity_matches
                and request_generation=execution_generation, false) as reporting_owned
        from candidates
        order by job_id, execution_id, lease_id
        """,
        (scoped_jobs, scoped_jobs, scoped_jobs, scoped_jobs, utc_datetime(now)),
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
