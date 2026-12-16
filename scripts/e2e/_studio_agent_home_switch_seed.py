"""Isolated real-API data for the #1636 Home-switch Chromium acceptance."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

from scripts.e2e._expansion_seed import AcceptanceApi, _bootstrap
from scripts.e2e._studio_agent_seed import HOME_ID, SHARE_TARGET_ID, _scoped_token, _tool_step

HOME_SWITCH_AGENT = "acceptance-home-switch-agent"
NONMEMBER_ID = "home_switch_nonmember"


def _register_agent(admin: AcceptanceApi, root: Path, request: dict[str, Any]) -> Path:
    data_dir = root / "data" / "e2e-run-expansion"
    script = data_dir / "studio-agent-home-switch.json"
    script.write_text(
        json.dumps(
            {
                "session_id": "acceptance-home-switch",
                "on_prompt": [
                    {
                        "notify": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {
                                "type": "text",
                                "text": "同一会话已接收；当前创作归属以实时 Home 为准。",
                            },
                        }
                    },
                    _tool_step("call-home-fixed-target", "request_run_create", request),
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    registry = admin.get("/api/admin/studio-agents")
    agents = [
        {key: agent[key] for key in ("id", "label", "command", "args", "source")}
        for agent in registry["agents"]
        if agent["id"] != HOME_SWITCH_AGENT
    ]
    agents.append(
        {
            "id": HOME_SWITCH_AGENT,
            "label": "Home Switch Acceptance Agent",
            "command": sys.executable,
            "args": [str(root / "tests" / "helpers" / "fake_acp_agent.py"), str(script)],
            "source": "manual",
        }
    )
    admin.put(
        "/api/admin/studio-agents",
        {
            "api_base": admin.base_url,
            "agents": agents,
            "revision": registry["revision"],
        },
    )
    return script


def seed_studio_agent_home_switch_environment(
    root: Path,
    base_url: str,
    studio: dict[str, Any],
    *,
    admin_username: str,
    admin_password: str,
    editor_username: str,
    editor_password: str,
) -> dict[str, Any]:
    admin = AcceptanceApi(base_url)
    _bootstrap(admin, admin_username, admin_password)
    admin.post("/api/workspaces", {"id": NONMEMBER_ID, "name": "无成员权限目标"})
    scoped = AcceptanceApi(base_url)
    scoped.session.headers["Authorization"] = (
        f"Bearer {_scoped_token(root / 'data' / 'e2e-run-expansion' / 'studio-agent-main.json')}"
    )
    request = scoped.post(
        f"/api/studio-agent/tools/target-workspaces/{SHARE_TARGET_ID}/action-requests",
        {
            "action": {
                "kind": "run_create",
                "items": [
                    {"type": "text", "filename": "fixed.txt", "content": "target stays fixed"}
                ],
            },
            "idempotency_key": "acceptance-home-switch-fixed-target-v1",
        },
    )["request"]
    _register_agent(admin, root, request)

    editor = AcceptanceApi(base_url)
    editor.post("/api/auth/login", {"username": editor_username, "password": editor_password})
    session = editor.post(
        f"/api/workspaces/{HOME_ID}/studio-chat/sessions",
        {"agent_id": HOME_SWITCH_AGENT, "title": "Home 切换 · 保留历史"},
    )["session"]
    session_id = str(session["id"])
    sent = editor.post(
        f"/api/workspaces/{HOME_ID}/studio-chat/sessions/{session_id}/messages",
        {"text": "Home A 的原始历史：保留这条消息和固定 target 请求。"},
    )
    if sent["message"]["content"]["text"].startswith("Home A") is False:
        raise RuntimeError(f"Home history was not accepted: {sent}")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        current = editor.get(f"/api/workspaces/{HOME_ID}/studio-chat/sessions/{session_id}")[
            "session"
        ]
        if current["status"] == "idle":
            break
        if current["status"] in {"error", "closed"}:
            raise RuntimeError(f"Home acceptance session failed: {current['error_detail']}")
        time.sleep(0.1)
    else:
        raise RuntimeError("Home acceptance session did not become idle")
    return {
        "session_id": session_id,
        "agent_id": HOME_SWITCH_AGENT,
        "origin_workspace_id": HOME_ID,
        "target_workspace_id": SHARE_TARGET_ID,
        "viewer_workspace_id": "handoff_source",
        "nonmember_workspace_id": NONMEMBER_ID,
        "request": request,
        "script": "studio-agent-home-switch.json",
        "editor_user_id": studio["editor_user_id"],
    }
