"""Real MCP node-publish requests and ACP receipts for #1659 acceptance."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import requests
import yaml

from scripts.e2e._expansion_seed import AcceptanceApi, _bootstrap
from scripts.e2e._studio_agent_seed import (
    HOME_ID,
    _create_session,
    _scoped_token,
    _tool_step,
)

PUBLISH_AGENT = "acceptance-node-publish-agent"
PUBLISH_TARGET = "node_publish_target"
NODE_KEYS = (
    "transform",
    "review_with_a_very_long_node_key_for_mobile_layout",
    "stale",
    "capability",
    "retyped",
    "deleted",
    "cancel",
    "race",
)


def _definition(workspace_id: str, *, changed: bool = False) -> str:
    nodes: dict[str, Any] = {
        "_start": {"type": "start"},
        "transform": {"type": "code", "label": "内容转换", "capability": ""},
        "review_with_a_very_long_node_key_for_mobile_layout": {
            "type": "code",
            "label": "审核一个用于移动端换行验收的长节点名称",
            "capability": "review.code",
        },
        "stale": {"type": "code", "capability": "stale.code"},
        "capability": {
            "type": "code",
            "capability": "capability.changed" if changed else "capability.original",
        },
        "retyped": (
            {"type": "approval", "label": "人工审批"}
            if changed
            else {"type": "code", "capability": "retyped"}
        ),
        "cancel": {"type": "code", "capability": "cancel.code"},
        "race": {"type": "code", "capability": "race.code"},
    }
    if not changed:
        nodes["deleted"] = {"type": "code", "capability": "deleted.code"}
    edges = [{"from": "_start", "to": "transform"}]
    previous = "transform"
    for node_key in NODE_KEYS[1:]:
        if node_key not in nodes:
            continue
        edges.append({"from": previous, "to": node_key})
        previous = node_key
    definition = {
        "schema_version": 2,
        "key": workspace_id,
        "label": "节点代码发布验收",
        "nodes": nodes,
        "edges": edges,
    }
    return yaml.safe_dump(definition, sort_keys=False, allow_unicode=True)


def _register_agent(admin: AcceptanceApi, root: Path, script: Path, steps: list[dict]) -> None:
    script.write_text(
        json.dumps({"session_id": "acceptance-node-publish", "on_prompt": steps}),
        encoding="utf-8",
    )
    current = admin.get("/api/admin/studio-agents")
    agents = [
        {key: item[key] for key in ("id", "label", "command", "args")}
        for item in current.get("agents", [])
        if item.get("id") != PUBLISH_AGENT
    ]
    agents.append(
        {
            "id": PUBLISH_AGENT,
            "label": "Acceptance Node Publish Agent",
            "command": sys.executable,
            "args": [str(root / "tests" / "helpers" / "fake_acp_agent.py"), str(script)],
        }
    )
    result = admin.put("/api/admin/studio-agents", {"api_base": admin.base_url, "agents": agents})
    if not any(item.get("id") == PUBLISH_AGENT for item in result.get("agents", [])):
        raise RuntimeError(f"Unable to register node-publish Studio agent: {result}")


def _sse_data(response: requests.Response) -> dict[str, Any]:
    for line in response.text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[len("data:") :].strip())
    raise RuntimeError(f"MCP response has no SSE data: {response.status_code} {response.text}")


def _mcp_post(
    session: requests.Session,
    base_url: str,
    token: str,
    payload: dict[str, Any],
    mcp_session: str | None = None,
) -> requests.Response:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
    }
    if mcp_session is not None:
        headers["Mcp-Session-Id"] = mcp_session
    response = session.post(
        f"{base_url}/api/studio-agent/mcp", json=payload, headers=headers, timeout=30
    )
    if not response.ok:
        raise RuntimeError(f"MCP call failed ({response.status_code}): {response.text[:1000]}")
    return response


def _create_with_real_mcp(
    scoped: AcceptanceApi,
    base_url: str,
    token: str,
    actions: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    initialized = _mcp_post(
        scoped.session,
        base_url,
        token,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "node-publish-acceptance", "version": "1"},
            },
        },
    )
    mcp_session = initialized.headers["mcp-session-id"]
    notified = _mcp_post(
        scoped.session,
        base_url,
        token,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        mcp_session,
    )
    if notified.status_code != 202:
        raise RuntimeError(f"MCP initialization notification failed: {notified.status_code}")
    requests_by_node: dict[str, dict[str, Any]] = {}
    for index, (node_key, action) in enumerate(actions.items(), start=10):
        response = _mcp_post(
            scoped.session,
            base_url,
            token,
            {
                "jsonrpc": "2.0",
                "id": index,
                "method": "tools/call",
                "params": {
                    "name": "request_node_code_publish",
                    "arguments": {
                        "target_workspace_id": PUBLISH_TARGET,
                        "node_key": node_key,
                        "expected_draft_hash": action["expected_draft_hash"],
                        "expected_capability": action["expected_capability"],
                        "idempotency_key": f"acceptance-node-publish-{node_key}-v1",
                    },
                },
            },
            mcp_session,
        )
        result = _sse_data(response).get("result", {})
        if result.get("isError"):
            raise RuntimeError(f"Real MCP request failed for {node_key}: {result}")
        request = json.loads(result["content"][0]["text"])["request"]
        if request["status"] != "pending" or request["action"] != action:
            raise RuntimeError(f"Unexpected real MCP pending receipt for {node_key}: {request}")
        requests_by_node[node_key] = request
    return requests_by_node


def seed_studio_agent_node_publish_environment(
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
    editor = AcceptanceApi(base_url)
    editor.post("/api/auth/login", {"username": editor_username, "password": editor_password})
    admin.post("/api/workspaces", {"id": PUBLISH_TARGET, "name": "节点发布验收目标"})
    admin.put(
        f"/api/workspaces/{PUBLISH_TARGET}/members",
        {"user_id": studio["editor_user_id"], "role": "editor"},
    )
    for node_key in NODE_KEYS:
        baseline = admin.put(
            f"/api/workspaces/{PUBLISH_TARGET}/nodes/{node_key}/code",
            {"code": f'def run(ctx):\n    return {{"node": "{node_key}", "version": "current"}}\n'},
        )
        admin.post(
            f"/api/workspaces/{PUBLISH_TARGET}/nodes/{node_key}/code/publish",
            {"expected_hash": baseline["code_hash"]},
        )
    published = admin.post(
        f"/api/workspaces/{PUBLISH_TARGET}/workflow-drafts/publish",
        {"definition_yaml": _definition(PUBLISH_TARGET)},
    )
    if not published.get("valid"):
        raise RuntimeError(f"Unable to publish node-publish baseline workflow: {published}")

    active = yaml.safe_load(_definition(PUBLISH_TARGET))["nodes"]
    actions: dict[str, dict[str, Any]] = {}
    for node_key in NODE_KEYS:
        long_comment = "长代码" * 300 if node_key == "transform" else node_key
        draft = admin.put(
            f"/api/workspaces/{PUBLISH_TARGET}/nodes/{node_key}/code",
            {
                "code": (
                    f"def run(ctx):\n    # {long_comment}\n"
                    f'    return {{"node": "{node_key}", "version": "agent"}}\n'
                )
            },
        )
        actions[node_key] = {
            "kind": "node_code_publish",
            "node_key": node_key,
            "expected_draft_hash": draft["code_hash"],
            "expected_capability": active[node_key].get("capability", ""),
        }

    data_dir = root / "data" / "e2e-run-expansion"
    bootstrap_script = data_dir / "studio-agent-node-publish-bootstrap.json"
    _register_agent(admin, root, bootstrap_script, [])
    bootstrap_session = _create_session(editor, PUBLISH_AGENT)
    token = _scoped_token(bootstrap_script)
    scoped = AcceptanceApi(base_url)
    scoped.session.headers["Authorization"] = f"Bearer {token}"
    requests_by_node = _create_with_real_mcp(scoped, base_url, token, actions)

    for node_key in NODE_KEYS:
        state = admin.get(f"/api/workspaces/{PUBLISH_TARGET}/nodes/{node_key}/code")
        if (
            state["version"] != 1
            or state["draft_code_hash"] != actions[node_key]["expected_draft_hash"]
        ):
            raise RuntimeError(f"MCP pending unexpectedly published {node_key}: {state}")

    admin.put(
        f"/api/workspaces/{PUBLISH_TARGET}/nodes/stale/code",
        {"code": 'def run(ctx):\n    return {"version": "REPLACEMENT_DRAFT"}\n'},
    )
    admin.put(
        f"/api/workspaces/{PUBLISH_TARGET}/nodes/race/code",
        {"code": 'def run(ctx):\n    return {"version": "RACE_REPLACEMENT"}\n'},
    )
    changed = admin.post(
        f"/api/workspaces/{PUBLISH_TARGET}/workflow-drafts/publish",
        {"definition_yaml": _definition(PUBLISH_TARGET, changed=True)},
    )
    if not changed.get("valid"):
        raise RuntimeError(f"Unable to publish changed node identities: {changed}")

    script = data_dir / "studio-agent-node-publish.json"
    steps = [
        {
            "notify": {
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "text",
                    "text": "已通过真实 MCP 为每个节点分别准备发布请求。请逐行核对并逐项确认。",
                },
            }
        }
    ]
    for node_key in NODE_KEYS:
        steps.append(
            _tool_step(
                f"call-node-publish-{node_key}",
                "mcp__agent-legion-studio__request_node_code_publish",
                requests_by_node[node_key],
            )
        )
    _register_agent(admin, root, script, steps)
    session_id = _create_session(editor, PUBLISH_AGENT)
    editor.request(
        "PATCH",
        f"/api/workspaces/{HOME_ID}/studio-chat/sessions/{session_id}",
        json={"title": "节点代码逐项发布"},
    )
    editor.request("DELETE", f"/api/workspaces/{HOME_ID}/studio-chat/sessions/{bootstrap_session}")
    return {
        "session_id": session_id,
        "agent_id": PUBLISH_AGENT,
        "home_workspace_id": HOME_ID,
        "target_workspace_id": PUBLISH_TARGET,
        "requests": {key: value["id"] for key, value in requests_by_node.items()},
        "request_payloads": requests_by_node,
        "real_mcp": True,
    }
