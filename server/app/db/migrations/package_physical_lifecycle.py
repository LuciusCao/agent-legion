"""Schema v127 (#1664): durable package tombstones and per-key reference releases.

Package and Share history remains readable after its owner stops new work. The
object rows keep their audit identities while explicit release timestamps remove
only their object-reference roots. Physical bytes remain the bounded GC's job.
"""

from __future__ import annotations

from typing import Any

from server.app.db.migration_entry import SchemaMigration
from server.app.db.migrations.artifact_ref_release import ARTIFACT_REF_MIGRATIONS
from server.app.db.migrations.node_memo_foundation import migrate_node_memo_foundation

_DDL = """
alter table workspace_packages add column if not exists tombstoned_at timestamptz;
alter table workspace_packages add column if not exists tombstoned_by text not null default '';
alter table release_package_items add column if not exists object_released_at timestamptz;
alter table package_share_items add column if not exists target_released_at timestamptz;
alter table package_share_targets add column if not exists deleted_by text not null default '';
alter table package_share_targets add column if not exists deleted_at timestamptz;

alter table package_share_targets drop constraint if exists package_share_targets_status_check;
alter table package_share_targets
  add constraint package_share_targets_status_check
  check(status in ('active', 'revoked', 'deleted'));

create table if not exists package_lifecycle_operations (
  id text primary key,
  kind text not null check(kind in ('source_tombstone', 'target_delete')),
  status text not null check(status in ('pending', 'completed', 'failed')),
  source_workspace_id text not null,
  source_package_id bigint not null,
  target_workspace_id text not null,
  target_id text references package_share_targets(id) on delete cascade,
  requested_by text not null,
  idempotency_key text not null,
  expected_generation bigint not null check(expected_generation >= 0),
  payload_hash text not null check(payload_hash ~ '^[0-9a-f]{64}$'),
  released_count integer not null default 0 check(released_count >= 0),
  pending_count integer not null default 0 check(pending_count >= 0),
  failed_count integer not null default 0 check(failed_count >= 0),
  created_at timestamptz not null default current_timestamp,
  updated_at timestamptz not null default current_timestamp,
  resolved_at timestamptz,
  unique(requested_by, source_workspace_id, source_package_id, target_workspace_id,
    kind, idempotency_key),
  check(
    (kind='source_tombstone' and target_id is null and expected_generation=0
      and target_workspace_id=source_workspace_id)
    or (kind='target_delete' and target_id is not null and expected_generation>=1)
  )
);
create index if not exists idx_package_lifecycle_operations_source
  on package_lifecycle_operations(source_workspace_id, source_package_id, kind, created_at);

create table if not exists package_lifecycle_object_releases (
  operation_id text not null references package_lifecycle_operations(id) on delete cascade,
  storage_key text not null check(length(storage_key) > 0),
  owner_kind text not null check(owner_kind in ('release_package_item', 'material')),
  owner_id text not null default '',
  owned boolean not null,
  status text not null default 'pending' check(status in ('pending', 'released', 'failed')),
  attempt_count integer not null default 0 check(attempt_count >= 0),
  error_code text not null default '',
  error_message text not null default '',
  created_at timestamptz not null default current_timestamp,
  updated_at timestamptz not null default current_timestamp,
  released_at timestamptz,
  primary key(operation_id, storage_key)
);
create index if not exists idx_package_lifecycle_release_key_status
  on package_lifecycle_object_releases(storage_key, status, operation_id);
create index if not exists idx_package_lifecycle_release_operation_status
  on package_lifecycle_object_releases(operation_id, status, storage_key);

create index if not exists idx_release_package_items_live_storage_key
  on release_package_items(storage_key) where object_released_at is null;
create index if not exists idx_package_share_items_live_target_storage_key
  on package_share_items(target_storage_key)
  where target_released_at is null and status in ('ready', 'reused');

create or replace function package_lifecycle_intent_immutable()
returns trigger language plpgsql as $$
begin
  if new.kind is distinct from old.kind
     or new.source_workspace_id is distinct from old.source_workspace_id
     or new.source_package_id is distinct from old.source_package_id
     or new.target_workspace_id is distinct from old.target_workspace_id
     or new.target_id is distinct from old.target_id
     or new.requested_by is distinct from old.requested_by
     or new.idempotency_key is distinct from old.idempotency_key
     or new.expected_generation is distinct from old.expected_generation
     or new.payload_hash is distinct from old.payload_hash
     or new.created_at is distinct from old.created_at then
    raise exception 'package lifecycle operation intent is immutable';
  end if;
  return new;
end;
$$;
drop trigger if exists package_lifecycle_operation_intent on package_lifecycle_operations;
create trigger package_lifecycle_operation_intent before update on package_lifecycle_operations
for each row execute function package_lifecycle_intent_immutable();

create or replace function package_release_intent_immutable()
returns trigger language plpgsql as $$
begin
  if new.operation_id is distinct from old.operation_id
     or new.storage_key is distinct from old.storage_key
     or new.owner_kind is distinct from old.owner_kind
     or new.owner_id is distinct from old.owner_id
     or new.owned is distinct from old.owned
     or new.created_at is distinct from old.created_at then
    raise exception 'package release intent is immutable';
  end if;
  if old.released_at is not null and new.released_at is distinct from old.released_at then
    raise exception 'a package release timestamp is immutable';
  end if;
  return new;
end;
$$;
drop trigger if exists package_lifecycle_release_intent on package_lifecycle_object_releases;
create trigger package_lifecycle_release_intent before update on package_lifecycle_object_releases
for each row execute function package_release_intent_immutable();

create or replace function package_source_tombstone_monotonic()
returns trigger language plpgsql as $$
begin
  if old.tombstoned_at is not null and (
       new.tombstoned_at is distinct from old.tombstoned_at
       or new.tombstoned_by is distinct from old.tombstoned_by
     ) then
    raise exception 'package source tombstone cannot be resurrected';
  end if;
  return new;
end;
$$;
drop trigger if exists workspace_packages_source_tombstone on workspace_packages;
create trigger workspace_packages_source_tombstone before update on workspace_packages
for each row execute function package_source_tombstone_monotonic();

create or replace function package_object_release_monotonic()
returns trigger language plpgsql as $$
begin
  if tg_table_name = 'release_package_items' then
    if old.object_released_at is not null
       and new.object_released_at is distinct from old.object_released_at then
      raise exception 'a released package object root cannot be resurrected';
    end if;
  else
    if old.target_released_at is not null
       and new.target_released_at is distinct from old.target_released_at then
      raise exception 'a released package target root cannot be resurrected';
    end if;
  end if;
  return new;
end;
$$;
drop trigger if exists release_package_items_object_release on release_package_items;
create trigger release_package_items_object_release before update on release_package_items
for each row execute function package_object_release_monotonic();
drop trigger if exists package_share_items_target_release on package_share_items;
create trigger package_share_items_target_release before update on package_share_items
for each row execute function package_object_release_monotonic();
"""


def migrate_package_physical_lifecycle(conn: Any) -> None:
    conn.execute(_DDL)


OBJECT_LIFECYCLE_MIGRATIONS = [
    *ARTIFACT_REF_MIGRATIONS,
    SchemaMigration(126, "node_memo_foundation", migrate_node_memo_foundation),
    SchemaMigration(127, "package_physical_lifecycle", migrate_package_physical_lifecycle),
]
