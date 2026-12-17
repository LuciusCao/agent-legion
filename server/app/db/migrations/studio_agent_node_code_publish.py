"""Schema v119 (#1659): allow confirmed node-code publish action requests."""

from __future__ import annotations

from typing import Any

_DDL = """
alter table studio_agent_action_requests
  drop constraint if exists studio_agent_action_requests_kind_check;
alter table studio_agent_action_requests
  add constraint studio_agent_action_requests_kind_check
  check(kind in (
    'release_manifest_update', 'release_package_create', 'package_share_create',
    'run_create', 'run_expansion_resume', 'workflow_draft_save',
    'node_code_draft_save', 'node_prompt_save', 'skill_version_save',
    'shared_materials_save', 'node_code_publish'
  ))
"""


def migrate_studio_agent_node_code_publish(conn: Any) -> None:
    conn.execute(_DDL)
