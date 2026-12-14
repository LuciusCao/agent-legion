"""Schema v116 (#1636): cascade acceptance evidence with its versioned entity."""

from __future__ import annotations

from typing import Any

_DDL = """
alter table studio_agent_action_node_code_acceptances
  drop constraint studio_agent_action_node_code_acceptances_entity_id_fkey;
alter table studio_agent_action_node_code_acceptances
  add constraint studio_agent_action_node_code_acceptances_entity_id_fkey
  foreign key(entity_id) references versioned_entities(id) on delete cascade
"""


def migrate_studio_agent_node_code_acceptance_cascade(conn: Any) -> None:
    conn.execute(_DDL)
