"""Tests for the in-app streamable-HTTP MCP endpoint (/api/studio-agent/mcp).

kimi >= 0.38 only accepts http/sse MCP servers in ACP session/new, so Studio
chat sessions point at this endpoint instead of a stdio subprocess. The ASGI
auth wrapper is the only guard on the mount (STUDIO-AGENT-001): no valid
studio-agent scoped Bearer token, no MCP handshake. Tool calls keep looping
back through the /api/studio-agent/tools/* route layer.
"""

from __future__ import annotations

import json

from server.app.auth.scoped_tokens import mint_scoped_token, revoke_scoped_token
from server.app.mcp_server.config import SESSION_ID_HEADER
from server.app.mcp_server.tool_client import ToolClient
from server.app.studio_chat.registry import StudioAgentRegistryStore

MCP_URL = "/api/studio-agent/mcp"

_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}

_ACCEPT = {"Accept": "application/json, text/event-stream"}
# The MCP transport validates the Host header against a localhost allowlist
# (DNS-rebinding protection); TestClient's default "testserver" host is 421'd.
_HOST = {"Host": "127.0.0.1:8000"}


def _mint(
    job_db,
    scope: str = "studio_agent",
    *,
    role: str = "admin",
    name: str | None = None,
    workspace_id: str | None = None,
) -> str:
    user_id = str(
        job_db.create_user(name or f"mcp-http-{scope}", password_hash=None, role=role)["id"]
    )
    return mint_scoped_token(job_db, user_id, scope=scope, origin="run", workspace_id=workspace_id)


def _post(client, token: str, payload: dict, session_id: str | None = None, mcp_session=None):
    headers = {"Authorization": f"Bearer {token}", **_ACCEPT, **_HOST}
    if session_id is not None:
        headers[SESSION_ID_HEADER] = session_id
    if mcp_session is not None:
        headers["Mcp-Session-Id"] = mcp_session
    return client.post(MCP_URL, json=payload, headers=headers)


def _sse_data(response) -> dict:
    for line in response.text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[len("data:") :].strip())
    raise AssertionError(f"no SSE data frame in response: {response.text!r}")


def _open_session(client, token: str) -> str:
    response = _post(client, token, _INITIALIZE)
    assert response.status_code == 200, response.text
    result = _sse_data(response)["result"]
    assert result["serverInfo"]["name"] == "agent-legion-studio"
    mcp_session = response.headers["mcp-session-id"]
    notified = _post(
        client,
        token,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        mcp_session=mcp_session,
    )
    assert notified.status_code == 202, notified.text
    return mcp_session


def test_mcp_endpoint_rejects_missing_token(anon_client) -> None:
    response = anon_client.post(MCP_URL, json=_INITIALIZE, headers={**_ACCEPT, **_HOST})
    assert response.status_code == 401


def test_mcp_endpoint_rejects_non_studio_scope(client, job_db) -> None:
    token = _mint(job_db, scope="other")
    response = _post(client, token, _INITIALIZE)
    assert response.status_code == 401


def test_mcp_endpoint_rejects_revoked_token(client, job_db) -> None:
    token = _mint(job_db)
    revoke_scoped_token(job_db, token)
    response = _post(client, token, _INITIALIZE)
    assert response.status_code == 401
    assert response.json()["code"] == "studio_agent_auth_required"
    assert "继续对话" in response.json()["detail"]
    assert "external MCP" in response.json()["detail"]


def test_initialize_and_tool_listing(client, job_db) -> None:
    token = _mint(job_db)
    mcp_session = _open_session(client, token)

    response = _post(
        client,
        token,
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        mcp_session=mcp_session,
    )
    assert response.status_code == 200, response.text
    names = sorted(tool["name"] for tool in _sse_data(response)["result"]["tools"])
    assert names == [
        "compare_jobs",
        "compare_target_jobs",
        "compare_workflow",
        "create_skill",
        "get_active_workflow",
        "get_agent_definitions",
        "get_agent_runtimes",
        "get_authoring_guide",
        "get_job_context",
        "get_job_detail",
        "get_node_code",
        "get_node_logs",
        "get_node_prompt",
        "get_preview_context",
        "get_preview_guide",
        "get_preview_panel",
        "get_publish_request_status",
        "get_runtime_models",
        "get_shared_materials",
        "get_skill",
        "get_studio_context",
        "get_target_action_request",
        "get_target_active_workflow",
        "get_target_job_detail",
        "get_target_job_input_sources",
        "get_target_node_code",
        "get_target_node_logs",
        "get_target_release_manifest",
        "get_target_release_package",
        "get_target_shared_materials",
        "get_target_skill",
        "get_target_workflow_draft",
        "get_workflow_draft",
        "list_accessible_workspaces",
        "list_jobs",
        "list_target_jobs",
        "list_target_release_manifest_revisions",
        "list_target_release_package_items",
        "list_target_release_package_jobs",
        "preview_target_run_expansion",
        "read_artifact",
        "read_target_artifact",
        "request_node_code_draft_save",
        "request_node_prompt_save",
        "request_package_share",
        "request_release_manifest_update",
        "request_release_package_create",
        "request_run_create",
        "request_run_expansion_resume",
        "request_shared_materials_save",
        "request_skill_version_save",
        "request_workflow_draft_save",
        "request_workflow_publish",
        "save_node_code_draft",
        "save_node_prompt",
        "save_preview_panel_draft",
        "save_shared_materials",
        "save_skill_version",
        "save_workflow_draft",
        "sync_shared_materials",
        "validate_skill",
        "validate_workflow",
    ]


def test_tool_call_forwards_token_and_session_binding(client, job_db, monkeypatch) -> None:
    token = _mint(job_db)
    mcp_session = _open_session(client, token)

    captured: dict = {}

    async def fake_call(self, method: str, path: str, body=None) -> str:
        captured["authorization"] = self._headers["Authorization"]
        captured["method"] = method
        captured["path"] = path
        return "ok"

    monkeypatch.setattr(ToolClient, "call", fake_call)
    response = _post(
        client,
        token,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "get_studio_context", "arguments": {}},
        },
        session_id="sess-xyz",
        mcp_session=mcp_session,
    )
    assert response.status_code == 200, response.text
    content = _sse_data(response)["result"]["content"]
    assert content[0]["text"] == "ok"
    assert captured["authorization"] == f"Bearer {token}"
    assert captured["path"].endswith("/chat-sessions/sess-xyz/context")


def test_loopback_api_base_follows_registry_edits(client, job_db, monkeypatch) -> None:
    """#158: the loopback api_base resolves per request, so an admin registry
    edit cannot split it from the URL injected into new chat sessions."""
    token = _mint(job_db)
    mcp_session = _open_session(client, token)

    captured: dict = {}

    async def fake_call(self, method: str, path: str, body=None) -> str:
        captured["api_base"] = self._api_base
        return "ok"

    monkeypatch.setattr(ToolClient, "call", fake_call)
    StudioAgentRegistryStore(job_db.dsn_identity).put(
        {"api_base": "http://10.0.0.9:9000", "agents": []}
    )
    response = _post(
        client,
        token,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "get_studio_context", "arguments": {}},
        },
        session_id="sess-xyz",
        mcp_session=mcp_session,
    )
    assert response.status_code == 200, response.text
    assert captured["api_base"] == "http://10.0.0.9:9000"


def test_mcp_mount_has_no_anonymous_path(anon_client) -> None:
    """#915 R2: the self-check rides the public /api/health; nothing under the
    MCP mount answers before the scoped-token guard (AGENTS.md §6)."""
    nonce = "0123456789abcdef" * 2
    probe = anon_client.get(f"/api/studio-agent/instance-probe?nonce={nonce}")
    assert probe.status_code == 401
    assert probe.json()["code"] == "studio_agent_auth_required"
    response = anon_client.post(MCP_URL, json=_INITIALIZE, headers={**_ACCEPT, **_HOST})
    assert response.status_code == 401


def test_member_tool_calls_fail_closed_before_rest_and_local_staging(
    client, job_db, monkeypatch
) -> None:
    created = client.post("/api/workspaces", json={"id": "member_home", "name": "Member Home"})
    assert created.status_code == 200, created.text
    editor = job_db.create_user("mcp-editor", password_hash=None, role="member")
    viewer = job_db.create_user("mcp-viewer", password_hash=None, role="member")
    for user, role in ((editor, "editor"), (viewer, "viewer")):
        job_db.upsert_workspace_member("member_home", str(user["id"]), role)
    editor_token = mint_scoped_token(job_db, str(editor["id"]), workspace_id="member_home")
    viewer_token = mint_scoped_token(job_db, str(viewer["id"]), workspace_id="member_home")
    editor_session = _open_session(client, editor_token)
    viewer_session = _open_session(client, viewer_token)

    async def unexpected_call(self, method: str, path: str, body=None) -> str:
        raise AssertionError(f"denied tool reached REST: {method} {path}")

    monkeypatch.setattr(ToolClient, "call", unexpected_call)
    dangerous_calls = (
        (
            editor_token,
            editor_session,
            "save_workflow_draft",
            {"workspace_id": "member_home", "definition_yaml": "key: x", "base_generation": 0},
            403,
        ),
        (
            editor_token,
            editor_session,
            "get_active_workflow",
            {"workspace_id": "member_home", "output_path": "member-forbidden.json"},
            403,
        ),
        (
            viewer_token,
            viewer_session,
            "request_run_create",
            {
                "target_workspace_id": "member_home",
                "items": [{"type": "text", "filename": "one.txt", "content": "one"}],
                "idempotency_key": "viewer-request-v1",
            },
            403,
        ),
    )
    for index, (token, mcp_session, name, arguments, status) in enumerate(dangerous_calls, 10):
        response = _post(
            client,
            token,
            {
                "jsonrpc": "2.0",
                "id": index,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
            mcp_session=mcp_session,
        )
        assert response.status_code == status, response.text
        assert response.json()["code"] == "studio_agent_member_forbidden"

    async def allowed_call(self, method: str, path: str, body=None) -> str:
        return "ok"

    monkeypatch.setattr(ToolClient, "call", allowed_call)
    allowed = _post(
        client,
        editor_token,
        {
            "jsonrpc": "2.0",
            "id": 20,
            "method": "tools/call",
            "params": {
                "name": "request_run_create",
                "arguments": dangerous_calls[2][3],
            },
        },
        mcp_session=editor_session,
    )
    assert allowed.status_code == 200, allowed.text
    assert _sse_data(allowed)["result"]["content"][0]["text"] == "ok"

    job_db.delete_workspace_member("member_home", str(editor["id"]))
    revoked = _post(
        client,
        editor_token,
        {
            "jsonrpc": "2.0",
            "id": 21,
            "method": "tools/call",
            "params": {
                "name": "get_active_workflow",
                "arguments": {"workspace_id": "member_home"},
            },
        },
        mcp_session=editor_session,
    )
    assert revoked.status_code == 404
