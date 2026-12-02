"""Schema v112 (#1569): human-confirmed Studio Agent action requests."""

from __future__ import annotations

from typing import Any

_DDL = """
create table if not exists studio_agent_action_requests (
  id text primary key,
  workspace_id text not null references workspaces(id) on delete cascade,
  kind text not null check(kind in (
    'release_manifest_update', 'release_package_create', 'package_share_create',
    'run_create', 'run_expansion_resume'
  )),
  requested_by text not null,
  idempotency_key text not null,
  payload_json text not null,
  payload_hash text not null check(payload_hash ~ '^[0-9a-f]{64}$'),
  status text not null check(status in (
    'pending', 'confirming', 'confirmed', 'cancelled', 'expired'
  )),
  version integer not null check(version > 0),
  created_at timestamptz not null default current_timestamp,
  expires_at timestamptz not null,
  confirmed_by text not null default '',
  confirmation_key text not null default '',
  claim_token text not null default '',
  claimed_at timestamptz,
  claim_expires_at timestamptz,
  resolved_at timestamptz,
  result_json text not null default '{}',
  last_error text not null default '',
  unique(requested_by, workspace_id, kind, idempotency_key)
);
create index if not exists idx_studio_agent_action_requests_target
  on studio_agent_action_requests(workspace_id, status, created_at);
create index if not exists idx_studio_agent_action_requests_expiry
  on studio_agent_action_requests(status, expires_at);

create table if not exists studio_agent_action_run_acceptances (
  request_id text not null references studio_agent_action_requests(id) on delete cascade,
  run_id text not null references runs(id) on delete cascade,
  created_at timestamptz not null default current_timestamp,
  primary key(request_id, run_id)
);
create index if not exists idx_studio_agent_run_acceptances_run
  on studio_agent_action_run_acceptances(run_id);

create or replace function studio_agent_action_request_intent_immutable()
returns trigger language plpgsql as $$
begin
  if new.workspace_id is distinct from old.workspace_id
    or new.kind is distinct from old.kind
    or new.requested_by is distinct from old.requested_by
    or new.idempotency_key is distinct from old.idempotency_key
    or new.payload_json is distinct from old.payload_json
    or new.payload_hash is distinct from old.payload_hash
    or new.created_at is distinct from old.created_at
    or new.expires_at is distinct from old.expires_at then
    raise exception 'studio agent action request intent is immutable';
  end if;
  return new;
end;
$$;
drop trigger if exists studio_agent_action_request_intent_immutable
  on studio_agent_action_requests;
create trigger studio_agent_action_request_intent_immutable
  before update on studio_agent_action_requests
  for each row execute function studio_agent_action_request_intent_immutable();
"""


def migrate_studio_agent_action_requests(conn: Any) -> None:
    conn.execute(_DDL)
