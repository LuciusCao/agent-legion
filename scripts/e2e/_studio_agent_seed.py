"""Seed real Studio Agent sessions and pending requests for #1569 acceptance."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

from scripts.e2e._expansion_seed import SOURCE_ID, AcceptanceApi, _bootstrap
from scripts.e2e._expansion_seed import TARGET_ID as HOME_ID

SHARE_TARGET_ID = "handoff_share_target"
FAKE_AGENT = "acceptance-studio-agent"


def _register_fake_agent(
    api: AcceptanceApi, root: Path, script_path: Path, script: dict[str, Any]
) -> None:
    script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    agent = root / "tests" / "helpers" / "fake_acp_agent.py"
    result = api.put(
        "/api/admin/studio-agents",
        {
            "api_base": api.base_url,
            "agents": [
                {
                    "id": FAKE_AGENT,
                    "label": "Acceptance Studio Agent",
                    "command": sys.executable,
                    "args": [str(agent), str(script_path)],
                }
            ],
        },
    )
    if not result.get("agents"):
        raise RuntimeError(f"Unable to register fake Studio agent: {result}")


def _create_session(api: AcceptanceApi, agent_id: str = FAKE_AGENT) -> str:
    response = api.post(
        f"/api/workspaces/{HOME_ID}/studio-chat/sessions",
        {"agent_id": agent_id, "title": "跨 Workspace 人工确认"},
    )
    return str(response["session"]["id"])


def _scoped_token(script_path: Path) -> str:
    def ready() -> bool:
        sink = Path(f"{script_path}.sink.jsonl")
        if not sink.exists():
            return False
        for line in sink.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            if event.get("received", {}).get("method") == "session/new":
                return True
        return False

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not ready():
        time.sleep(0.1)
    if not ready():
        raise RuntimeError("Studio agent did not receive session/new")
    for line in Path(f"{script_path}.sink.jsonl").read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        received = event.get("received", {})
        if received.get("method") != "session/new":
            continue
        server = received["params"]["mcpServers"][0]
        headers = {item["name"]: item["value"] for item in server["headers"]}
        return headers["Authorization"].removeprefix("Bearer ")
    raise RuntimeError("Studio scoped token missing")


def _tool_step(tool_call_id: str, title: str, request: dict[str, Any]) -> dict[str, Any]:
    output = json.dumps({"request": request}, ensure_ascii=False)
    return {
        "notify": {
            "sessionUpdate": "tool_call",
            "toolCallId": tool_call_id,
            "title": title,
            "status": "completed",
            "rawInput": {"target_workspace_id": request["target_workspace_id"]},
            "rawOutput": [{"type": "text", "text": output}],
        }
    }


def seed_studio_agent_environment(
    root: Path,
    base_url: str,
    expansion: dict[str, Any],
    *,
    admin_username: str,
    admin_password: str,
    editor_username: str,
    editor_password: str,
) -> dict[str, Any]:
    admin = AcceptanceApi(base_url)
    _bootstrap(admin, admin_username, admin_password)
    admin.post("/api/workspaces", {"id": SHARE_TARGET_ID, "name": "验收分享目标"})
    editor = admin.post(
        "/api/users",
        {
            "username": editor_username,
            "password": editor_password,
            "display_name": "Acceptance Editor",
            "role": "member",
        },
    )
    memberships = {HOME_ID: "editor", SHARE_TARGET_ID: "editor", SOURCE_ID: "viewer"}
    for ws, role in memberships.items():
        admin.put(f"/api/workspaces/{ws}/members", {"user_id": editor["id"], "role": role})
    admin.put(
        f"/api/workspaces/{SHARE_TARGET_ID}/members",
        {"user_id": expansion["viewer_user_id"], "role": "viewer"},
    )
    editor_api = AcceptanceApi(base_url)
    editor_api.post("/api/auth/login", {"username": editor_username, "password": editor_password})

    data_dir = root / "data" / "e2e-run-expansion"
    bootstrap_script = data_dir / "studio-agent-bootstrap.json"
    _register_fake_agent(admin, root, bootstrap_script, {"session_id": "acceptance-bootstrap"})
    bootstrap_session = _create_session(editor_api)
    token = _scoped_token(bootstrap_script)
    scoped = AcceptanceApi(base_url)
    scoped.session.headers["Authorization"] = f"Bearer {token}"

    package = scoped.get(
        f"/api/studio-agent/tools/target-workspaces/{SOURCE_ID}/packages/{expansion['package_id']}"
    )
    preview = scoped.get(
        f"/api/studio-agent/tools/target-workspaces/{HOME_ID}/runs/{expansion['run_id']}/items?limit=100"
    )
    manifest = scoped.get(f"/api/studio-agent/tools/target-workspaces/{HOME_ID}/release-manifest")
    share_action = {
        "kind": "package_share_create",
        "source_workspace_id": SOURCE_ID,
        "source_package_id": expansion["package_id"],
        "expected_package_manifest_hash": package["package_manifest_hash"],
    }
    intent = {
        "kind": "release_manifest_update",
        "artifact_names": ["acceptance_result.json", "acceptance_report.md"],
        "expected_revision": manifest["revision"],
        "expected_manifest_hash": manifest["manifest_hash"],
    }
    run_create_action = {
        "kind": "run_create",
        "mode": "async",
        "items": [{"type": "material", "material_id": expansion["manifest_material_id"]}],
    }
    resume_action = {
        "kind": "run_expansion_resume",
        "run_id": expansion["run_id"],
        "planning_content_hash": preview["planning_content_hash"],
        "items_total": expansion["items_total"],
    }

    def create(target: str, action: dict[str, Any], key: str) -> dict[str, Any]:
        return scoped.post(
            f"/api/studio-agent/tools/target-workspaces/{target}/action-requests",
            {"action": action, "idempotency_key": key},
        )["request"]

    requests = {
        "share": create(SHARE_TARGET_ID, share_action, "acceptance-share-v1"),
        "manifest": create(HOME_ID, intent, "acceptance-manifest-v1"),
        "manifest_cancel": create(HOME_ID, dict(intent, artifact_names=["cancel.json"]), "mc"),
        "run_create": create(HOME_ID, run_create_action, "acceptance-run-create-v1"),
        "run_resume": create(HOME_ID, resume_action, "acceptance-run-resume-v1"),
        "cancel": create(SHARE_TARGET_ID, share_action, "acceptance-share-cancel-v1"),
        "revoke": create(SHARE_TARGET_ID, share_action, "acceptance-share-revoke-v1"),
    }
    main_script = data_dir / "studio-agent-main.json"
    manifest_tool = "mcp__agent-legion-studio__request_release_manifest_update"
    steps = [
        {
            "notify": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "已按当前权限创建待确认请求；请逐项核对。"},
            }
        },
        _tool_step("call-share", "request_package_share", requests["share"]),
        _tool_step("call-manifest", manifest_tool, requests["manifest"]),
        _tool_step("call-manifest-cancel", manifest_tool, requests["manifest_cancel"]),
        _tool_step("call-run-create", "request_run_create", requests["run_create"]),
        _tool_step("call-run-resume", "request_run_expansion_resume", requests["run_resume"]),
        _tool_step("call-cancel", "request_package_share", requests["cancel"]),
        _tool_step("call-revoke", "request_package_share", requests["revoke"]),
    ]
    script = {"session_id": "acceptance-main", "on_prompt": steps}
    _register_fake_agent(admin, root, main_script, script)
    session_id = _create_session(editor_api)
    session_path = f"/api/workspaces/{HOME_ID}/studio-chat/sessions/{bootstrap_session}"
    editor_api.request("DELETE", session_path)
    return {
        "session_id": session_id,
        "agent_id": FAKE_AGENT,
        "source_workspace_id": SOURCE_ID,
        "home_workspace_id": HOME_ID,
        "share_target_workspace_id": SHARE_TARGET_ID,
        "run_id": expansion["run_id"],
        "planning_content_hash": preview["planning_content_hash"],
        "items_total": expansion["items_total"],
        "requests": {key: value["id"] for key, value in requests.items()},
        "request_payloads": requests,
        "editor_user_id": editor["id"],
    }


def print_expansion_runtime(runtime: dict[str, Any], runtime_path: Path) -> None:
    printable = {
        "url": runtime["frontend_url"],
        "backend_url": runtime["backend_url"],
        "admin": runtime["admin"],
        "viewer": runtime["viewer"],
        **({"editor": runtime["editor"]} if runtime.get("editor") else {}),
        **(
            {
                "studio": {
                    "session_id": runtime["studio"]["session_id"],
                    "requests": runtime["studio"]["requests"],
                }
            }
            if runtime.get("studio")
            else {}
        ),
        "workspaces": {
            "source": runtime["seed"]["source_workspace_id"],
            "target": runtime["seed"]["target_workspace_id"],
        },
        "run_id": runtime["seed"]["run_id"],
        "prepared_items": runtime["seed"]["items_total"],
        "runtime_file": str(runtime_path),
    }
    print(json.dumps(printable, ensure_ascii=False, indent=2))
