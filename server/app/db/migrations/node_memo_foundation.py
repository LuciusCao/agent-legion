"""Schema v126 (#1697): secret revisions and node memo persistence.

Source job/run ids are audit provenance, deliberately without foreign keys:
memo entries outlive source-job deletion. Object references instead belong to
their workspace-scoped entry and protect the immutable source key until the
entry is invalidated or evicted.
"""

from __future__ import annotations

from typing import Any

_DDL = """
alter table workspace_secrets add column if not exists revision uuid;
alter table instance_secrets add column if not exists revision uuid;
update workspace_secrets set revision=gen_random_uuid() where revision is null;
update instance_secrets set revision=gen_random_uuid() where revision is null;
alter table workspace_secrets
  alter column revision set default gen_random_uuid(),
  alter column revision set not null;
alter table instance_secrets
  alter column revision set default gen_random_uuid(),
  alter column revision set not null;

create table if not exists node_memo_entries (
  id text primary key,
  workspace_id text not null references workspaces(id) on delete cascade,
  node_key text not null check(length(node_key) > 0),
  fingerprint_version integer not null check(fingerprint_version > 0),
  fingerprint_hash text not null check(fingerprint_hash ~ '^[0-9a-f]{64}$'),
  code_hash text not null check(code_hash ~ '^[0-9a-f]{64}$'),
  input_hash text not null check(input_hash ~ '^[0-9a-f]{64}$'),
  effective_config_hash text not null check(effective_config_hash ~ '^[0-9a-f]{64}$'),
  source_job_id text not null,
  source_node_run_id bigint not null,
  source_execution_generation integer not null check(source_execution_generation >= 0),
  status text not null default 'active' check(status in ('active', 'invalidated', 'evicted')),
  status_reason text not null default '',
  created_at timestamptz not null default current_timestamp,
  updated_at timestamptz not null default current_timestamp,
  closed_at timestamptz,
  unique(workspace_id, id),
  check(
    (status='active' and closed_at is null)
    or (status<>'active' and closed_at is not null)
  )
);
create index if not exists idx_node_memo_entries_fingerprint
  on node_memo_entries(
    workspace_id, node_key, fingerprint_version, fingerprint_hash, status, created_at desc, id
  );

create table if not exists node_memo_object_refs (
  workspace_id text not null,
  entry_id text not null,
  name text not null check(length(name) > 0),
  storage_key text not null,
  size_bytes bigint not null check(size_bytes >= 0),
  content_hash text not null check(content_hash ~ '^[0-9a-f]{64}$'),
  created_at timestamptz not null default current_timestamp,
  released_at timestamptz,
  primary key(entry_id, name),
  foreign key(workspace_id, entry_id)
    references node_memo_entries(workspace_id, id) on delete cascade
);
create index if not exists idx_node_memo_object_refs_storage_key
  on node_memo_object_refs(storage_key) where released_at is null;
"""


def migrate_node_memo_foundation(conn: Any) -> None:
    conn.execute(_DDL)
