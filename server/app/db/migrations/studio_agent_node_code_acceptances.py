"""Schema v115 (#1636): transaction-bound node-code action acceptance evidence."""

from __future__ import annotations

from typing import Any

_DDL = """
create table if not exists studio_agent_action_node_code_acceptances (
  request_id text primary key references studio_agent_action_requests(id) on delete cascade,
  entity_id text not null references versioned_entities(id),
  result_json text not null,
  created_at timestamptz not null default current_timestamp
)
"""


def migrate_studio_agent_node_code_acceptances(conn: Any) -> None:
    conn.execute(_DDL)
