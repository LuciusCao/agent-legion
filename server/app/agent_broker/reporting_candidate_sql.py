"""Job-scoped reporting candidates using correlated indexed identity probes.

OFFSET 0 is a semantic no-op that prevents subquery pull-up into global joins.
"""

from __future__ import annotations

_LEASE_LINKS = (
    "r.lease_id=l.id",
    "r.execution_id=l.execution_id",
    "r.node_run_id is not null and r.node_run_id=l.node_run_id",
)
_REQUEST_LINKS = (
    "l.id=r.lease_id",
    "l.execution_id=r.execution_id",
    "r.node_run_id is not null and l.node_run_id=r.node_run_id",
)


def _lease_pairs(link: str) -> str:
    return (
        "select l.id as lease_id, r.execution_id as request_execution_id "
        "from scoped_leases l cross join lateral ("
        "select r.execution_id from agent_execution_requests r where " + link + " offset 0) r"
    )


def _request_pairs(link: str) -> str:
    return (
        "select l.id as lease_id, r.execution_id as request_execution_id "
        "from scoped_requests r cross join lateral ("
        "select l.id from executor_leases l where l.status='active' and " + link + " offset 0) l"
    )


def _no_request_links(alias: str = "l") -> str:
    return "\n".join(
        "  and not exists (select 1 from agent_execution_requests r where " + link + " offset 0)"
        for link in (
            f"r.lease_id={alias}.id",
            f"r.execution_id={alias}.execution_id",
            f"r.node_run_id is not null and r.node_run_id={alias}.node_run_id",
        )
    )


def _no_lease_links() -> str:
    return "\n".join(
        "  and not exists (select 1 from executor_leases l where l.status='active' and "
        + link
        + " offset 0)"
        for link in (
            "l.id=r.lease_id",
            "l.execution_id=r.execution_id",
            "r.node_run_id is not null and l.node_run_id=r.node_run_id",
        )
    )


_CANDIDATE_BRANCHES = (
    *[_lease_pairs(link) for link in _LEASE_LINKS],
    "select l.id as lease_id, null as request_execution_id from scoped_leases l\n"
    "where true\n" + _no_request_links(),
    *[_request_pairs(link) for link in _REQUEST_LINKS],
    "select null as lease_id, r.execution_id as request_execution_id from scoped_requests r\n"
    "where r.state='reporting'\n"
    + _no_lease_links()
    + """
  and (exists (
    select 1 from node_runs nr where nr.id=r.node_run_id and nr.status='running' offset 0
  ) or not exists (
    select 1 from executor_leases finished
    join node_runs finished_run on finished_run.id=finished.node_run_id
      and finished_run.job_id=r.job_id and finished_run.node_key=r.node_key
      and finished_run.execution_generation=r.execution_generation
    where finished.id=r.lease_id and finished.status='released'
      and finished.execution_id=r.execution_id and finished.job_id=r.job_id
      and finished.node_key=r.node_key and finished.node_run_id=r.node_run_id
      and finished.execution_generation=r.execution_generation
    offset 0
  ))""",
)

REPORTING_CANDIDATES_SQL = (
    """with scoped_leases as (
  select id, execution_id, node_run_id from executor_leases
  where status='active' and job_id = any(%s)
),
scoped_requests as (
  select execution_id, job_id, node_key, lease_id, node_run_id, execution_generation, state
  from agent_execution_requests where job_id = any(%s)
),
candidates as (
"""
    + "\nunion\n".join(_CANDIDATE_BRANCHES)
    + """
)
select coalesce(job_id, request_job_id) as job_id,
       coalesce(node_key, request_node_key) as node_key,
       coalesce(execution_id, request_execution_id) as execution_id,
       coalesce(lease_id, '') as lease_id,
       coalesce(node_run_id, request_node_run_id, 0) as node_run_id,
       coalesce(execution_generation, request_generation, 0) as execution_generation,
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
from (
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
  from candidates c
  left join lateral (
    select l.* from executor_leases l where l.id=c.lease_id offset 0
  ) l on true
  left join lateral (
    select r.* from agent_execution_requests r where r.execution_id=c.request_execution_id offset 0
  ) r on true
  left join lateral (
    select nr.* from node_runs nr where nr.id=coalesce(l.node_run_id, r.node_run_id) offset 0
  ) nr on true
) identified
order by job_id, execution_id, lease_id
"""
)
