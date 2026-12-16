"""Public session projection; internal startup_attempt_id is deliberately excluded."""

from __future__ import annotations

import json
from typing import Any

_SESSION_COLUMNS = (
    "id, workspace_id, home_workspace_id, home_generation, user_id, agent_id, title, status, acp_session_id,"
    " capability_snapshot_json, session_modes_json, config_options_json,"
    " allow_all_permissions, mcp_status,"
    " selected_node_key, draft_yaml, usage_json, compacting,"
    " error_detail, created_at, updated_at, closed_at, deleted_at, archived_at"
)


def _session_record(row: Any) -> dict[str, Any]:
    record = dict(row)
    record["capability_snapshot"] = json.loads(record.pop("capability_snapshot_json") or "{}")
    modes_json, options_json = record.pop("session_modes_json"), record.pop("config_options_json")
    record["session_modes"] = json.loads(modes_json) if modes_json is not None else None
    record["config_options"] = json.loads(options_json) if options_json is not None else None
    usage_json = record.pop("usage_json")
    record["usage"] = json.loads(usage_json) if usage_json is not None else None
    return record
