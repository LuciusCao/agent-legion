"""Admin-owned authoring request used by the post-turn canvas refresh browser test."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from scripts.e2e._expansion_seed import AcceptanceApi
from scripts.e2e._studio_agent_admin_code_seed import prepare_admin_code_request
from scripts.e2e._studio_agent_seed import _scoped_token, _tool_step

ADMIN_AUTHORING_AGENT = "acceptance-studio-admin-refresh-agent"
ADMIN_WORKFLOW_TARGET = "handoff_editor_target"


def _put_admin_agent(admin: AcceptanceApi, script: Path, steps: list[dict]) -> None:
    script.write_text(
        json.dumps({"session_id": "acceptance-admin-refresh", "on_prompt": steps}),
        encoding="utf-8",
    )
    current = admin.get("/api/admin/studio-agents")
    agents = [agent for agent in current["agents"] if agent["id"] != ADMIN_AUTHORING_AGENT]
    agents.append(
        {
            "id": ADMIN_AUTHORING_AGENT,
            "label": "Acceptance Admin Refresh Agent",
            "command": sys.executable,
            "args": [str(script.parents[2] / "tests/helpers/fake_acp_agent.py"), str(script)],
        }
    )
    result = admin.put(
        "/api/admin/studio-agents",
        {
            "api_base": current["api_base"],
            "agents": agents,
            "revision": current["revision"],
        },
    )
    if not any(agent["id"] == ADMIN_AUTHORING_AGENT for agent in result["agents"]):
        raise RuntimeError("Unable to register admin refresh Studio agent")


def prepare_admin_refresh(
    admin: AcceptanceApi,
    root: Path,
    definition: Callable[[str], str],
) -> dict[str, Any]:
    admin.post(
        "/api/workspaces",
        {"id": ADMIN_WORKFLOW_TARGET, "name": "验收回合后确认目标"},
    )
    saved = admin.put(
        f"/api/workspaces/{ADMIN_WORKFLOW_TARGET}/workflow-draft",
        {
            "definition_yaml": definition(ADMIN_WORKFLOW_TARGET).replace(
                "内容审核", "回合前画布节点"
            ),
            "base_generation": 0,
        },
    )
    if saved.get("generation") != 1:
        raise RuntimeError(f"Unable to seed admin target draft: {saved}")

    script = root / "data/e2e-run-expansion/studio-agent-admin-refresh.json"
    _put_admin_agent(admin, script, [])
    bootstrap_session = admin.post(
        f"/api/workspaces/{ADMIN_WORKFLOW_TARGET}/studio-chat/sessions",
        {"agent_id": ADMIN_AUTHORING_AGENT, "title": "画布刷新引导"},
    )["session"]["id"]
    scoped = AcceptanceApi(admin.base_url)
    scoped.session.headers["Authorization"] = f"Bearer {_scoped_token(script)}"
    action = {
        "kind": "workflow_draft_save",
        "definition_yaml": definition(ADMIN_WORKFLOW_TARGET)
        .replace("定向创作当前版本", "回合后确认的新 Workflow")
        .replace("内容审核", "回合后画布节点")
        .replace("当前提示词", "回合后确认的新提示词"),
        "expected_base_generation": 1,
    }
    request = scoped.post(
        f"/api/studio-agent/tools/target-workspaces/{ADMIN_WORKFLOW_TARGET}/action-requests",
        {"action": action, "idempotency_key": "acceptance-admin-refresh-v1"},
    )["request"]
    code_request = prepare_admin_code_request(admin, scoped, ADMIN_WORKFLOW_TARGET)
    return {
        "script": script,
        "bootstrap_session": bootstrap_session,
        "request": request,
        "code_request": code_request,
    }


def finish_admin_refresh(admin: AcceptanceApi, prepared: dict[str, Any]) -> dict[str, Any]:
    steps = [
        {
            "notify": {
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "text",
                    "text": "已整理 Workflow 草稿建议；回合结束后仍可核对并保存。",
                },
            }
        },
        _tool_step(
            "call-admin-refresh-workflow",
            "request_workflow_draft_save",
            prepared["request"],
        ),
        _tool_step(
            "call-admin-refresh-code",
            "request_node_code_draft_save",
            prepared["code_request"],
        ),
    ]
    _put_admin_agent(admin, prepared["script"], steps)
    session_id = admin.post(
        f"/api/workspaces/{ADMIN_WORKFLOW_TARGET}/studio-chat/sessions",
        {"agent_id": ADMIN_AUTHORING_AGENT, "title": "回合结束后确认刷新"},
    )["session"]["id"]
    admin.request(
        "DELETE",
        f"/api/workspaces/{ADMIN_WORKFLOW_TARGET}/studio-chat/sessions/{prepared['bootstrap_session']}",
    )
    return {
        "session_id": session_id,
        "agent_id": ADMIN_AUTHORING_AGENT,
        "workspace_id": ADMIN_WORKFLOW_TARGET,
        "request": prepared["request"],
        "code_request": prepared["code_request"],
    }
