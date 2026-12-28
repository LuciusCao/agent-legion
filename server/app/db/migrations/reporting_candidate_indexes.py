"""Schema v128 (#1695): index job-scoped reporting candidate identity links."""

from __future__ import annotations

from typing import Any

_DDL = """
create index if not exists idx_agent_requests_job on agent_execution_requests(job_id);
create index if not exists idx_agent_requests_lease on agent_execution_requests(lease_id);
create index if not exists idx_executor_leases_active_node_run
  on executor_leases(node_run_id) where status = 'active';
"""


def migrate_reporting_candidate_indexes(conn: Any) -> None:
    conn.execute(_DDL)
