"""Schema v109 (#120): immutable release-package intents and frozen contents.

Legacy ``workspace_packages`` rows keep their original ZIP/path shape and get
no synthetic jobs or items. New rows own an append-only selection snapshot;
job and item rows deliberately have no FK to source jobs or artifact manifests,
so reruns and source deletion cannot rewrite package history.
"""

from __future__ import annotations

from typing import Any

_DDL = """
alter table workspace_packages add column if not exists kind text not null default 'legacy';
alter table workspace_packages add column if not exists status text not null default 'ready';
alter table workspace_packages add column if not exists idempotency_key text;
alter table workspace_packages add column if not exists request_hash text not null default '';
alter table workspace_packages add column if not exists release_manifest_id text not null default '';
alter table workspace_packages add column if not exists release_manifest_revision integer not null default -1;
alter table workspace_packages add column if not exists release_manifest_hash text not null default '';
alter table workspace_packages add column if not exists release_manifest_json text not null default '';
alter table workspace_packages add column if not exists package_manifest_hash text not null default '';
alter table workspace_packages add column if not exists operation_id text not null default '';
alter table workspace_packages add column if not exists retry_of_package_id bigint;
alter table workspace_packages add column if not exists created_by text not null default '';
alter table workspace_packages add column if not exists succeeded_count integer not null default 0;
alter table workspace_packages add column if not exists failed_count integer not null default 0;
alter table workspace_packages add column if not exists error_message text not null default '';
alter table workspace_packages add column if not exists build_token text not null default '';
alter table workspace_packages add column if not exists build_claimed_at timestamptz;
alter table workspace_packages add column if not exists updated_at timestamptz not null default current_timestamp;
alter table workspace_packages add column if not exists finished_at timestamptz;

create unique index if not exists workspace_packages_release_idempotency
  on workspace_packages(workspace_id, idempotency_key)
  where idempotency_key is not null;
create index if not exists idx_workspace_packages_release_history
  on workspace_packages(workspace_id, created_at desc, id desc);

create table if not exists release_package_jobs (
  id text primary key,
  package_id bigint not null references workspace_packages(id) on delete cascade,
  seq integer not null,
  job_id text not null,
  source_id text not null default '',
  workflow_revision_id text not null default '',
  workflow_definition_hash text not null default '',
  workflow_snapshot_json text not null default '',
  job_snapshot_json text not null default '{}',
  status text not null check(status in ('pending', 'building', 'succeeded', 'failed', 'cancelled')),
  reason_code text,
  message text,
  created_at timestamptz not null default current_timestamp,
  updated_at timestamptz not null default current_timestamp,
  unique(package_id, seq),
  unique(package_id, job_id)
);
create index if not exists idx_release_package_jobs_source on release_package_jobs(job_id);

create table if not exists release_package_items (
  id text primary key,
  package_id bigint not null references workspace_packages(id) on delete cascade,
  package_job_id text not null references release_package_jobs(id) on delete cascade,
  seq integer not null,
  job_id text not null,
  workflow_revision_id text not null default '',
  node_key text not null default '',
  artifact_name text not null,
  artifact_version text not null default '',
  entry_path text not null,
  source_storage_key text not null default '',
  source_size_bytes bigint not null,
  source_content_hash text not null default '',
  storage_key text not null,
  content_hash text not null default '',
  size_bytes bigint,
  status text not null check(status in ('pending', 'ready', 'failed', 'cancelled')),
  reason_code text,
  message text,
  created_at timestamptz not null default current_timestamp,
  updated_at timestamptz not null default current_timestamp,
  unique(package_id, seq),
  unique(package_id, package_job_id, node_key, artifact_name),
  unique(package_id, entry_path)
);
create index if not exists idx_release_package_items_job on release_package_items(package_job_id, seq);
create index if not exists idx_release_package_items_key on release_package_items(storage_key);

create or replace function release_package_row_immutable()
returns trigger language plpgsql as $$
begin
  if new.id is distinct from old.id
     or new.workspace_id is distinct from old.workspace_id
     or new.kind is distinct from old.kind
     or new.idempotency_key is distinct from old.idempotency_key
     or new.request_hash is distinct from old.request_hash
     or new.release_manifest_id is distinct from old.release_manifest_id
     or new.release_manifest_revision is distinct from old.release_manifest_revision
     or new.release_manifest_hash is distinct from old.release_manifest_hash
     or new.release_manifest_json is distinct from old.release_manifest_json
     or new.retry_of_package_id is distinct from old.retry_of_package_id
     or new.created_by is distinct from old.created_by
     or new.created_at is distinct from old.created_at then
    raise exception 'release package identity is immutable';
  end if;
  if old.package_manifest_hash <> '' and new.package_manifest_hash is distinct from old.package_manifest_hash then
    raise exception 'release package manifest hash is immutable';
  end if;
  return new;
end;
$$;
drop trigger if exists workspace_packages_release_immutable on workspace_packages;
create trigger workspace_packages_release_immutable before update on workspace_packages
for each row execute function release_package_row_immutable();

create or replace function release_package_job_immutable()
returns trigger language plpgsql as $$
begin
  if tg_op = 'DELETE' then
    if not exists (select 1 from workspace_packages where id = old.package_id) then
      return old;
    end if;
    raise exception 'release package jobs are append-only';
  end if;
  if new.id is distinct from old.id
     or new.package_id is distinct from old.package_id
     or new.seq is distinct from old.seq
     or new.job_id is distinct from old.job_id
     or new.source_id is distinct from old.source_id
     or new.workflow_revision_id is distinct from old.workflow_revision_id
     or new.workflow_definition_hash is distinct from old.workflow_definition_hash
     or new.workflow_snapshot_json is distinct from old.workflow_snapshot_json
     or new.job_snapshot_json is distinct from old.job_snapshot_json then
    raise exception 'release package job identity is immutable';
  end if;
  return new;
end;
$$;
drop trigger if exists release_package_jobs_immutable on release_package_jobs;
create trigger release_package_jobs_immutable before update or delete on release_package_jobs
for each row execute function release_package_job_immutable();

create or replace function release_package_item_immutable()
returns trigger language plpgsql as $$
begin
  if tg_op = 'DELETE' then
    if not exists (select 1 from workspace_packages where id = old.package_id) then
      return old;
    end if;
    raise exception 'release package items are append-only';
  end if;
  if new.id is distinct from old.id
     or new.package_id is distinct from old.package_id
     or new.package_job_id is distinct from old.package_job_id
     or new.seq is distinct from old.seq
     or new.job_id is distinct from old.job_id
     or new.workflow_revision_id is distinct from old.workflow_revision_id
     or new.node_key is distinct from old.node_key
     or new.artifact_name is distinct from old.artifact_name
     or new.artifact_version is distinct from old.artifact_version
     or new.entry_path is distinct from old.entry_path
     or new.source_storage_key is distinct from old.source_storage_key
     or new.source_size_bytes is distinct from old.source_size_bytes
     or new.source_content_hash is distinct from old.source_content_hash
     or new.storage_key is distinct from old.storage_key then
    raise exception 'release package item identity is immutable';
  end if;
  if (old.content_hash <> '' and new.content_hash is distinct from old.content_hash)
     or (old.size_bytes is not null and new.size_bytes is distinct from old.size_bytes) then
    raise exception 'release package raw identity is immutable';
  end if;
  return new;
end;
$$;
drop trigger if exists release_package_items_immutable on release_package_items;
create trigger release_package_items_immutable before update or delete on release_package_items
for each row execute function release_package_item_immutable();
"""


def migrate_release_packages(conn: Any) -> None:
    """Create the release-package model without backfilling legacy packages."""
    conn.execute(_DDL)
