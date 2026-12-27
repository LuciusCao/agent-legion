"""Schema v129 (#1697): bounded operational history for node memo outcomes.

Events belong to the target job's current generation and never redefine node or
cache state. Composite ownership keys keep workspace, job, node and optional run
identities aligned; owner deletion removes this operational history with the job.
"""

from __future__ import annotations

from typing import Any

_DDL = """
create unique index if not exists idx_jobs_id_workspace on jobs(id, workspace_id);
create unique index if not exists idx_node_runs_id_job_node_generation
  on node_runs(id, job_id, node_key, execution_generation);

create table if not exists node_memo_events (
  id text primary key check(id ~ '^[0-9a-f]{64}$'),
  workspace_id text not null,
  job_id text not null,
  node_key text not null,
  execution_generation integer not null check(execution_generation >= 0),
  node_run_id bigint,
  event text not null check(event in (
    'memo_cache_miss',
    'memo_cache_defer',
    'memo_cache_publication_unknown',
    'memo_cache_store_failed'
  )),
  reason text not null default '' check(length(reason) <= 128),
  fingerprint_version integer check(fingerprint_version is null or fingerprint_version > 0),
  fingerprint_hash text check(
    fingerprint_hash is null or fingerprint_hash ~ '^[0-9a-f]{64}$'
  ),
  node_execution_started boolean,
  worker_claim_count integer check(worker_claim_count is null or worker_claim_count >= 0),
  sandbox_start_count integer check(sandbox_start_count is null or sandbox_start_count >= 0),
  business_external_http_count integer check(
    business_external_http_count is null or business_external_http_count >= 0
  ),
  cache_write_attempted boolean,
  occurrence_count integer not null default 1 check(occurrence_count > 0),
  first_seen_at timestamptz not null default current_timestamp,
  last_seen_at timestamptz not null default current_timestamp,
  foreign key(job_id, workspace_id) references jobs(id, workspace_id) on delete cascade,
  foreign key(job_id, node_key) references job_nodes(job_id, node_key) on delete cascade,
  foreign key(node_run_id, job_id, node_key, execution_generation)
    references node_runs(id, job_id, node_key, execution_generation) on delete cascade
);
create index if not exists idx_node_memo_events_job_generation
  on node_memo_events(job_id, execution_generation, node_key, last_seen_at desc, id);
"""


def migrate_node_memo_events(conn: Any) -> None:
    conn.execute(_DDL)
