"""Schema v114 (#1636): allow confirmed target-authoring action kinds."""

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
    'shared_materials_save'
  ))
"""


def migrate_studio_agent_authoring_action_kinds(conn: Any) -> None:
    conn.execute(_DDL)
