"""Schema v111 (#1565): internal run expansion planning and generic lineage.

Planning remains run_batches infrastructure, not a RunPlan product entity.
Source IDs are audit values rather than cross-workspace foreign keys; target
jobs own their lineage rows and ordinary job deletion cascades them away.
"""

from __future__ import annotations

from typing import Any

_DDL = """
alter table run_batches add column if not exists planning_run_id text not null default '';
alter table run_batches add column if not exists planning_job_id text not null default '';
alter table run_batches add column if not exists resume_status text not null default '';
alter table run_batches add column if not exists planning_not_before timestamptz;

alter table run_batches drop constraint if exists run_batches_status_check;
alter table run_batches add constraint run_batches_status_check
  check(status in (
    'pending', 'planning', 'running', 'awaiting_confirmation', 'paused',
    'failed', 'completed', 'cancelled'
  ));
drop index if exists idx_run_batches_active;
create index if not exists idx_run_batches_active on run_batches(status, updated_at)
  where status in ('pending', 'planning', 'running');
create unique index if not exists idx_run_batches_planning_run
  on run_batches(planning_run_id) where planning_run_id <> '';

create table if not exists run_item_sources (
  id text primary key,
  workspace_id text not null references workspaces(id) on delete cascade,
  run_id text not null references runs(id) on delete cascade,
  job_id text not null references jobs(id) on delete cascade,
  item_index integer not null check(item_index >= 0),
  source_workspace_id text not null,
  source_package_id bigint not null,
  source_package_item_id text not null,
  source_job_id text not null,
  source_workflow_revision_id text not null default '',
  source_node_key text not null default '',
  source_artifact_name text not null default '',
  source_artifact_version text not null default '',
  source_content_hash text not null,
  target_bundle_id text not null,
  target_material_id text not null,
  target_content_hash text not null,
  params_json text not null default '{}',
  created_at timestamptz not null default current_timestamp,
  unique(job_id, source_package_item_id),
  unique(run_id, item_index, source_package_item_id)
);
create index if not exists idx_run_item_sources_job on run_item_sources(job_id, item_index, id);
create index if not exists idx_run_item_sources_source_job
  on run_item_sources(source_workspace_id, source_job_id, source_package_id);
create index if not exists idx_run_item_sources_target_material
  on run_item_sources(workspace_id, target_material_id, job_id);

create or replace function run_item_sources_immutable()
returns trigger language plpgsql as $$
begin
  raise exception 'run item source lineage is immutable';
end;
$$;
drop trigger if exists run_item_sources_immutable on run_item_sources;
create trigger run_item_sources_immutable before update on run_item_sources
for each row execute function run_item_sources_immutable();
"""


def migrate_run_expansion(conn: Any) -> None:
    conn.execute(_DDL)
