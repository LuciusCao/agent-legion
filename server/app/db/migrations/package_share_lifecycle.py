"""Schema v122 (#1664): stable package-share authorization targets and receipts.

Copy status and copy generation stay on ``package_shares``. A stable target owns
only the current authorization generation; every Share freezes the generation it
was accepted under. Revocation and an explicit later Share advance that target
generation, so historical receipts survive without restoring old authorization.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

_DDL = """
create table if not exists package_share_targets (
  id text primary key,
  source_workspace_id text not null,
  source_package_id bigint not null,
  workspace_id text not null references workspaces(id) on delete cascade,
  generation bigint not null default 1 check(generation >= 1),
  status text not null default 'active' check(status in ('active', 'revoked')),
  revoked_by text not null default '',
  revoked_at timestamptz,
  created_at timestamptz not null default current_timestamp,
  updated_at timestamptz not null default current_timestamp,
  unique(source_workspace_id, source_package_id, workspace_id)
);
create index if not exists idx_package_share_targets_package
  on package_share_targets(source_workspace_id, source_package_id, workspace_id);
create index if not exists idx_package_share_targets_target
  on package_share_targets(workspace_id, status, source_package_id);

alter table package_shares add column if not exists target_id text;
alter table package_shares add column if not exists target_generation bigint;
drop trigger if exists package_shares_identity_immutable on package_shares;

create table if not exists package_share_lifecycle_operations (
  id text primary key,
  target_id text not null references package_share_targets(id) on delete cascade,
  kind text not null check(kind in ('revoke')),
  requested_by text not null,
  idempotency_key text not null,
  expected_generation bigint not null check(expected_generation >= 1),
  payload_hash text not null check(payload_hash ~ '^[0-9a-f]{64}$'),
  status text not null check(status in ('pending', 'confirmed', 'cancelled', 'expired')),
  version integer not null check(version > 0),
  created_at timestamptz not null default current_timestamp,
  expires_at timestamptz not null,
  confirmed_by text not null default '',
  confirmation_key text not null default '',
  resolved_at timestamptz,
  result_json text not null default '{}',
  unique(requested_by, target_id, kind, idempotency_key)
);
create index if not exists idx_package_share_lifecycle_operations_target
  on package_share_lifecycle_operations(target_id, status, created_at);
create index if not exists idx_package_share_lifecycle_operations_expiry
  on package_share_lifecycle_operations(status, expires_at);

create or replace function package_share_target_lifecycle()
returns trigger language plpgsql as $$
begin
  if new.id is distinct from old.id
     or new.source_workspace_id is distinct from old.source_workspace_id
     or new.source_package_id is distinct from old.source_package_id
     or new.workspace_id is distinct from old.workspace_id
     or new.created_at is distinct from old.created_at then
    raise exception 'package share target identity is immutable';
  end if;
  if new.generation < old.generation then
    raise exception 'package share target generation cannot move backwards';
  end if;
  if new.generation = old.generation and (
       new.status is distinct from old.status
       or new.revoked_by is distinct from old.revoked_by
       or new.revoked_at is distinct from old.revoked_at
     ) then
    raise exception 'package share target lifecycle requires a new generation';
  end if;
  return new;
end;
$$;
drop trigger if exists package_share_targets_lifecycle on package_share_targets;
create trigger package_share_targets_lifecycle before update on package_share_targets
for each row execute function package_share_target_lifecycle();

create or replace function package_share_lifecycle_operation_intent_immutable()
returns trigger language plpgsql as $$
begin
  if new.target_id is distinct from old.target_id
     or new.kind is distinct from old.kind
     or new.requested_by is distinct from old.requested_by
     or new.idempotency_key is distinct from old.idempotency_key
     or new.expected_generation is distinct from old.expected_generation
     or new.payload_hash is distinct from old.payload_hash
     or new.created_at is distinct from old.created_at
     or new.expires_at is distinct from old.expires_at then
    raise exception 'package share lifecycle operation intent is immutable';
  end if;
  return new;
end;
$$;
drop trigger if exists package_share_lifecycle_operation_intent
  on package_share_lifecycle_operations;
create trigger package_share_lifecycle_operation_intent
  before update on package_share_lifecycle_operations
for each row execute function package_share_lifecycle_operation_intent_immutable();
"""

_SHARE_TARGET_IMMUTABLE = """
create or replace function package_share_identity_immutable()
returns trigger language plpgsql as $$
begin
  if new.id is distinct from old.id
     or new.source_workspace_id is distinct from old.source_workspace_id
     or new.source_package_id is distinct from old.source_package_id
     or new.target_workspace_id is distinct from old.target_workspace_id
     or new.idempotency_key is distinct from old.idempotency_key
     or new.request_hash is distinct from old.request_hash
     or new.package_manifest_hash is distinct from old.package_manifest_hash
     or new.created_by is distinct from old.created_by
     or new.created_at is distinct from old.created_at then
    raise exception 'package share identity is immutable';
  end if;
  if new.target_id is distinct from old.target_id
     or new.target_generation is distinct from old.target_generation then
    raise exception 'package share target identity is immutable';
  end if;
  if new.generation < old.generation then
    raise exception 'package share generation cannot move backwards';
  end if;
  if old.status = 'ready' and (
       new.status is distinct from old.status
       or new.generation is distinct from old.generation
       or new.receipt_json is distinct from old.receipt_json
     ) then
    raise exception 'a ready package share receipt is immutable';
  end if;
  return new;
end;
$$;
"""


def migrate_package_share_lifecycle(conn: Any) -> None:
    conn.execute(_DDL)
    triples = conn.execute(
        """
        select distinct source_workspace_id, source_package_id, target_workspace_id
        from package_shares
        order by source_workspace_id, source_package_id, target_workspace_id
        """
    ).fetchall()
    for row in triples:
        identity = [
            str(row["source_workspace_id"]),
            int(row["source_package_id"]),
            str(row["target_workspace_id"]),
        ]
        target_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            "agent-legion:v122:" + json.dumps(identity, separators=(",", ":")),
        ).hex
        conn.execute(
            """
            insert into package_share_targets(
              id, source_workspace_id, source_package_id, workspace_id
            ) values (%s, %s, %s, %s)
            on conflict(source_workspace_id, source_package_id, workspace_id)
            do nothing
            """,
            (target_id, *identity),
        )
        conn.execute(
            """
            update package_shares set target_id=%s, target_generation=1
            where source_workspace_id=%s and source_package_id=%s and target_workspace_id=%s
            """,
            (target_id, *identity),
        )
    missing = conn.execute(
        "select count(*) as n from package_shares"
        " where target_id is null or target_generation is null"
    ).fetchone()
    if int(missing["n"]):
        raise RuntimeError("package share target backfill was incomplete")
    conn.execute(
        """
        alter table package_shares alter column target_id set not null;
        alter table package_shares alter column target_generation set not null;
        alter table package_shares drop constraint if exists package_shares_target_generation_valid;
        alter table package_shares
          add constraint package_shares_target_generation_valid check(target_generation >= 1);
        alter table package_shares drop constraint if exists package_shares_target_id_fkey;
        alter table package_shares
          add constraint package_shares_target_id_fkey
          foreign key(target_id) references package_share_targets(id) on delete cascade;
        """
    )
    conn.execute(_SHARE_TARGET_IMMUTABLE)
    conn.execute(
        """
        create trigger package_shares_identity_immutable before update on package_shares
        for each row execute function package_share_identity_immutable()
        """
    )
