"""Schema v120 (#1663): persist canonical Studio Agent action-request keys."""

from __future__ import annotations

from typing import Any

_DDL = """
create table if not exists studio_agent_action_request_keys (
  requested_by text not null,
  workspace_id text not null,
  kind text not null,
  idempotency_key text not null,
  request_id text not null references studio_agent_action_requests(id) on delete cascade,
  created_at timestamptz not null default current_timestamp,
  primary key(requested_by, workspace_id, kind, idempotency_key)
);
create index if not exists idx_studio_agent_action_request_keys_request
  on studio_agent_action_request_keys(request_id);
"""

_BACKFILL = """
insert into studio_agent_action_request_keys(
  requested_by, workspace_id, kind, idempotency_key, request_id, created_at
)
select r.requested_by, r.workspace_id, r.kind, r.idempotency_key, r.id, r.created_at
from studio_agent_action_requests r
on conflict do nothing
"""

_IMMUTABLE_FUNCTION = """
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
"""


def _rename_constraint(conn: Any, actual_name: str, new_name: str) -> None:
    actual = '"' + actual_name.replace('"', '""') + '"'
    target = '"' + new_name.replace('"', '""') + '"'
    conn.execute(f"alter table studio_agent_action_requests rename constraint {actual} to {target}")


def _has_single_immutable_trigger(conn: Any) -> bool:
    trigger = conn.execute(
        "select count(*) as n, count(*) filter ("
        " where tgname='studio_agent_action_request_intent_immutable'"
        " and tgfoid='studio_agent_action_request_intent_immutable'::regproc"
        " and tgenabled='O' and tgtype=19"
        ") as expected_n from pg_trigger"
        " where tgrelid='studio_agent_action_requests'::regclass"
        " and tgenabled<>'D' and (tgtype & 19)=19 and not tgisinternal"
    ).fetchone()
    return bool(trigger["n"] == 1 and trigger["expected_n"] == 1)


def _normalize_workspace_column(conn: Any) -> None:
    rows = conn.execute(
        "select column_name from information_schema.columns"
        " where table_schema=current_schema()"
        " and table_name='studio_agent_action_requests'"
        " and column_name in ('workspace_id', 'target_workspace_id')"
    ).fetchall()
    columns = {str(row["column_name"]) for row in rows}
    if columns == {"workspace_id"}:
        return
    if columns != {"target_workspace_id"}:
        raise RuntimeError("studio agent action request workspace identity conflict")
    constraints = conn.execute(
        "select conname, contype, pg_get_constraintdef(oid) as definition from pg_constraint"
        " where conrelid='studio_agent_action_requests'::regclass"
    ).fetchall()
    unique_names = [
        str(row["conname"])
        for row in constraints
        if row["contype"] == "u"
        and row["definition"] == "UNIQUE (requested_by, target_workspace_id, kind, idempotency_key)"
    ]
    foreign_names = [
        str(row["conname"])
        for row in constraints
        if row["contype"] == "f"
        and row["definition"]
        == "FOREIGN KEY (target_workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE"
    ]
    if not _has_single_immutable_trigger(conn) or len(unique_names) != 1 or len(foreign_names) != 1:
        raise RuntimeError("studio agent action request legacy shape conflict")
    conn.execute(
        "alter table studio_agent_action_requests rename column target_workspace_id to workspace_id"
    )
    _rename_constraint(
        conn,
        unique_names[0],
        "studio_agent_action_requests_requested_by_workspace_id_kind_key",
    )
    _rename_constraint(conn, foreign_names[0], "studio_agent_action_requests_workspace_id_fkey")
    conn.execute(_IMMUTABLE_FUNCTION)
    if not _has_single_immutable_trigger(conn):
        raise RuntimeError("studio agent action request trigger acceptance conflict")


def migrate_studio_agent_action_request_keys(conn: Any) -> None:
    _normalize_workspace_column(conn)
    conn.execute(_DDL)
    conn.execute(_BACKFILL)
    conflict = conn.execute(
        "select r.id, k.request_id from studio_agent_action_requests r"
        " left join studio_agent_action_request_keys k on"
        " k.requested_by=r.requested_by and k.workspace_id=r.workspace_id"
        " and k.kind=r.kind and k.idempotency_key=r.idempotency_key"
        " where k.request_id is null or k.request_id <> r.id limit 1"
    ).fetchone()
    if conflict is not None:
        raise RuntimeError("studio agent action request key backfill conflict")
    inconsistent = conn.execute(
        "select k.request_id from studio_agent_action_request_keys k"
        " join studio_agent_action_requests r on r.id=k.request_id"
        " where k.requested_by<>r.requested_by or k.workspace_id<>r.workspace_id"
        " or k.kind<>r.kind limit 1"
    ).fetchone()
    if inconsistent is not None:
        raise RuntimeError("studio agent action request key identity conflict")
