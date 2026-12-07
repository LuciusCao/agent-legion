"""Schema v110 (#1548): immutable-package shares and material provenance.

Share rows own attempts and receipts; item rows retain every generation's
source/target identity. Source package/job IDs are audit values, not foreign
keys, so source deletion cannot retract already-published target materials.
Target material/bundle IDs are deliberately FK-less on share items: deleting
target content must not delete the receipt or make a same-key retry revive it.
"""

from __future__ import annotations

from typing import Any

_DDL = """
create table if not exists package_shares (
  id text primary key,
  source_workspace_id text not null,
  source_package_id bigint not null,
  target_workspace_id text not null references workspaces(id) on delete cascade,
  idempotency_key text not null,
  request_hash text not null,
  package_manifest_hash text not null,
  status text not null check(status in ('copying', 'ready', 'failed')),
  generation integer not null default 1 check(generation >= 1),
  claim_token text not null default '',
  claimed_at timestamptz,
  receipt_json text not null default '{}',
  error_code text not null default '',
  error_message text not null default '',
  created_by text not null default '',
  created_at timestamptz not null default current_timestamp,
  updated_at timestamptz not null default current_timestamp,
  finished_at timestamptz,
  unique(source_workspace_id, idempotency_key)
);
create index if not exists idx_package_shares_target
  on package_shares(target_workspace_id, created_at desc, id);
create index if not exists idx_package_shares_package
  on package_shares(source_workspace_id, source_package_id, created_at desc, id);

create table if not exists package_share_items (
  id text primary key,
  share_id text not null references package_shares(id) on delete cascade,
  generation integer not null,
  seq integer not null,
  item_kind text not null check(item_kind in ('artifact', 'manifest')),
  source_package_item_id text not null default '',
  source_job_id text not null default '',
  source_workflow_revision_id text not null default '',
  source_node_key text not null default '',
  source_artifact_name text not null default '',
  source_artifact_version text not null default '',
  source_entry_path text not null default '',
  source_storage_key text not null default '',
  source_etag text not null default '',
  source_content_hash text not null default '',
  source_size_bytes bigint not null default 0,
  target_bundle_id text not null default '',
  target_material_id text not null default '',
  target_storage_key text not null default '',
  target_content_hash text not null default '',
  target_size_bytes bigint,
  status text not null check(status in ('pending', 'ready', 'reused', 'failed', 'superseded')),
  reason_code text not null default '',
  message text not null default '',
  created_at timestamptz not null default current_timestamp,
  updated_at timestamptz not null default current_timestamp,
  unique(share_id, generation, seq)
);
create index if not exists idx_package_share_items_current
  on package_share_items(share_id, generation, seq);
create index if not exists idx_package_share_items_material
  on package_share_items(target_material_id);

create table if not exists material_provenances (
  id text primary key,
  material_id text not null references materials(id) on delete cascade,
  workspace_id text not null references workspaces(id) on delete cascade,
  source_kind text not null,
  source_workspace_id text not null default '',
  source_id text not null default '',
  source_version text not null default '',
  source_hash text not null default '',
  operation_id text not null default '',
  provenance_json text not null default '{}',
  created_at timestamptz not null default current_timestamp,
  unique(material_id, source_kind, source_workspace_id, source_id, source_version, operation_id)
);
create index if not exists idx_material_provenances_workspace_material
  on material_provenances(workspace_id, material_id, created_at, id);
create index if not exists idx_material_provenances_source
  on material_provenances(source_kind, source_workspace_id, source_id);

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
drop trigger if exists package_shares_identity_immutable on package_shares;
create trigger package_shares_identity_immutable before update on package_shares
for each row execute function package_share_identity_immutable();
"""


def migrate_package_shares(conn: Any) -> None:
    """Create package-share attempts and generic target-material provenance."""
    conn.execute(_DDL)
