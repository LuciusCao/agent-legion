"""Schema v117 (#1636): durable Studio chat Home identity and switch intents."""

from __future__ import annotations

from typing import Any

_DDL = """
alter table studio_chat_sessions
  add column if not exists home_workspace_id text
  references workspaces(id) on delete cascade;
update studio_chat_sessions
  set home_workspace_id=workspace_id
  where home_workspace_id is null;
alter table studio_chat_sessions
  alter column home_workspace_id set not null;
alter table studio_chat_sessions
  add column if not exists home_generation bigint not null default 1
  check(home_generation > 0);

create table if not exists studio_chat_home_switches (
  session_id text not null references studio_chat_sessions(id) on delete cascade,
  intent_id text not null check(char_length(intent_id) > 0),
  from_workspace_id text not null references workspaces(id) on delete cascade,
  target_workspace_id text not null references workspaces(id) on delete cascade,
  expected_generation bigint not null check(expected_generation > 0),
  generation bigint not null check(generation > 0),
  status text not null check(status in ('switching', 'applied', 'failed')),
  created_at timestamptz not null default current_timestamp,
  resolved_at timestamptz,
  primary key(session_id, intent_id)
);
create index if not exists idx_studio_chat_home_switches_session
  on studio_chat_home_switches(session_id, created_at);
"""


def migrate_studio_chat_home_switch(conn: Any) -> None:
    conn.execute(_DDL)
