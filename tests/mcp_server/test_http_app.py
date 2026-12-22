"""Tests for the in-app streamable-HTTP MCP endpoint (/api/studio-agent/mcp).

kimi >= 0.38 only accepts http/sse MCP servers in ACP session/new, so Studio
chat sessions point at this endpoint instead of a stdio subprocess. The ASGI
auth wrapper is the only guard on the mount (STUDIO-AGENT-001): no valid
studio-agent scoped Bearer token, no MCP handshake. Tool calls keep looping
back through the /api/studio-agent/tools/* route layer.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx

from server.app.auth.scoped_tokens import (
    authenticate_scoped_token,
    mint_scoped_token,
    revoke_scoped_token,
)
from server.app.auth.sessions import hash_token
from server.app.mcp_server.config import SESSION_ID_HEADER
from server.app.mcp_server.tool_client import ToolClient
from server.app.services.workflow_revisions import WorkflowRevisionService
from server.app.studio_chat.registry import StudioAgentRegistryStore
from tests.helpers import load_builtin_definition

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


def _post(
    client,
    token: str,
    payload: dict,
    session_id: str | None = None,
    mcp_session=None,
    extra_headers=None,
):
    headers = {"Authorization": f"Bearer {token}", **_ACCEPT, **_HOST}
    headers.update(extra_headers or {})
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


def _open_session(client, token: str, session_id: str | None = None) -> str:
    response = _post(client, token, _INITIALIZE, session_id=session_id)
    assert response.status_code == 200, response.text
    result = _sse_data(response)["result"]
    assert result["serverInfo"]["name"] == "agent-legion-studio"
    mcp_session = response.headers["mcp-session-id"]
    notified = _post(
        client,
        token,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        session_id=session_id,
        mcp_session=mcp_session,
    )
    assert notified.status_code == 202, notified.text
    return mcp_session


def _publish_workflow(job_db, workspace_id: str) -> None:
    definition = replace(
        load_builtin_definition("education_video_problems_generation"),
        key=workspace_id,
        label=f"Workflow {workspace_id}",
    )
    WorkflowRevisionService(job_db).ensure_active_revision(workspace_id, definition)


def _publish_secret_workflow(job_db, workspace_id: str, secret: str) -> None:
    from server.app.services.node_code_seeding import seed_workspace_node_code
    from server.app.services.node_codes import NodeCodeService
    from server.app.services.workflow_draft_publish import publish_workflow_draft

    node_key = "intake_knowledge_points"
    seed_workspace_node_code(
        NodeCodeService(job_db),
        workspace_id,
        workspace_id,
        node_key,
        (Path(__file__).parents[2] / "workflow_nodes/example_intake.py").read_text(
            encoding="utf-8"
        ),
        "HTTP MCP secret-canary seed",
    )
    definition_yaml = f"""
key: {workspace_id}
label: Secret workflow
nodes:
  intake_knowledge_points:
    type: code
    capability: intake_knowledge_points
    config_schema:
      type: object
      properties:
        credential:
          type: string
          secret_ref: true
    config:
      credential: {secret}
    outputs: [knowledge_point.json]
"""
    ok, errors = publish_workflow_draft(job_db, workspace_id, definition_yaml)
    assert (ok, errors) == (True, [])


def _use_test_loopback(client, monkeypatch) -> None:
    api_base = "http://127.0.0.1:8000"
    real_async_client = httpx.AsyncClient

    class LoopbackClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, method, url, json=None, headers=None):
            transport = httpx.ASGITransport(app=client.app)
            async with real_async_client(transport=transport, base_url=api_base) as loopback:
                response = await loopback.request(method, url, json=json, headers=headers)
            return SimpleNamespace(status_code=response.status_code, text=response.text)

    monkeypatch.setattr("server.app.mcp_server.tool_client.httpx.AsyncClient", LoopbackClient)


def _member_with_token(job_db, username: str, memberships: dict[str, str]) -> tuple[str, str]:
    user_id = str(job_db.create_user(username, password_hash=None, role="member")["id"])
    for workspace_id, role in memberships.items():
        job_db.upsert_workspace_member(workspace_id, user_id, role)
    return user_id, mint_scoped_token(job_db, user_id, workspace_id="dialogue_home")


def _tool_call(
    client,
    token: str,
    mcp_session: str,
    name: str,
    arguments: dict,
    *,
    session_id=None,
    extra_headers=None,
):
    return _post(
        client,
        token,
        {
            "jsonrpc": "2.0",
            "id": 30,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
        session_id=session_id,
        mcp_session=mcp_session,
        extra_headers=extra_headers,
    )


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
        "list_target_release_packages",
        "preview_target_run_expansion",
        "read_artifact",
        "read_target_artifact",
        "request_node_code_draft_save",
        "request_node_code_publish",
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
        (
            viewer_token,
            viewer_session,
            "request_node_code_publish",
            {
                "target_workspace_id": "member_home",
                "node_key": "intake_knowledge_points",
                "expected_draft_hash": "a" * 64,
                "expected_capability": "intake_knowledge_points",
                "idempotency_key": "viewer-node-publish-v1",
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


def test_home_viewer_target_editor_can_create_pending_request_through_real_mcp(
    client, job_db, monkeypatch
) -> None:
    for workspace_id in ("dialogue_home", "dialogue_target"):
        created = client.post("/api/workspaces", json={"id": workspace_id, "name": workspace_id})
        assert created.status_code == 200, created.text
    _publish_workflow(job_db, "dialogue_target")
    _user_id, token = _member_with_token(
        job_db,
        "home-viewer-target-editor",
        {"dialogue_home": "viewer", "dialogue_target": "editor"},
    )
    _use_test_loopback(client, monkeypatch)
    mcp_session = _open_session(client, token)

    response = _tool_call(
        client,
        token,
        mcp_session,
        "request_run_create",
        {
            "target_workspace_id": "dialogue_target",
            "items": [{"type": "text", "filename": "one.txt", "content": "one"}],
            "idempotency_key": "home-viewer-target-editor-v1",
        },
    )

    assert response.status_code == 200, response.text
    result = _sse_data(response)["result"]
    request = json.loads(result["content"][0]["text"])["request"]
    assert request["target_workspace_id"] == "dialogue_target"
    assert request["status"] == "pending"


def test_node_code_publish_real_mcp_parks_pending_without_publishing(
    client, job_db, monkeypatch
) -> None:
    from server.app.services.node_codes import NodeCodeService

    for workspace_id in ("dialogue_home", "dialogue_target"):
        created = client.post("/api/workspaces", json={"id": workspace_id, "name": workspace_id})
        assert created.status_code == 200, created.text
    _publish_workflow(job_db, "dialogue_target")
    service = NodeCodeService(job_db)
    draft = service.save_draft(
        "dialogue_target",
        "dialogue_target",
        "intake_knowledge_points",
        "def run(ctx):\n    return {'pending': True}\n",
        "user:agent",
    )
    before = [
        (row["version"], row["status"], row["code_hash"])
        for row in service.list_versions(
            "dialogue_target", "dialogue_target", "intake_knowledge_points"
        )
    ]
    _user_id, token = _member_with_token(
        job_db,
        "node-publish-loopback",
        {"dialogue_home": "viewer", "dialogue_target": "editor"},
    )
    _use_test_loopback(client, monkeypatch)
    mcp_session = _open_session(client, token)

    response = _tool_call(
        client,
        token,
        mcp_session,
        "request_node_code_publish",
        {
            "target_workspace_id": "dialogue_target",
            "node_key": "intake_knowledge_points",
            "expected_draft_hash": draft["code_hash"],
            "expected_capability": "intake_knowledge_points",
            "idempotency_key": "node-publish-loopback-v1",
        },
    )

    assert response.status_code == 200, response.text
    result = _sse_data(response)["result"]
    request = json.loads(result["content"][0]["text"])["request"]
    assert request["status"] == "pending"
    assert request["action"]["kind"] == "node_code_publish"
    assert request["action"]["expected_draft_hash"] == draft["code_hash"]
    after = [
        (row["version"], row["status"], row["code_hash"])
        for row in service.list_versions(
            "dialogue_target", "dialogue_target", "intake_knowledge_points"
        )
    ]
    assert after == before


def test_real_mcp_same_token_and_session_reads_a_b_a_then_applies_role_changes(
    client, job_db, monkeypatch, caplog
) -> None:
    caplog.set_level(logging.INFO, logger="agent_legion.studio_agent_target_audit")
    for workspace_id in ("dialogue_home", "dialogue_a", "dialogue_b"):
        created = client.post("/api/workspaces", json={"id": workspace_id, "name": workspace_id})
        assert created.status_code == 200, created.text
        _publish_workflow(job_db, workspace_id)
    user_id, token = _member_with_token(
        job_db,
        "fixed-home-dialogue",
        {"dialogue_home": "viewer", "dialogue_a": "viewer", "dialogue_b": "editor"},
    )
    chat_session = job_db.create_studio_chat_session("dialogue_home", user_id, "agent-x")
    _use_test_loopback(client, monkeypatch)
    mcp_session = _open_session(client, token, session_id=chat_session)

    reads = []
    for target in ("dialogue_a", "dialogue_b", "dialogue_a"):
        response = _tool_call(
            client,
            token,
            mcp_session,
            "get_target_active_workflow",
            {"target_workspace_id": target},
            session_id=chat_session,
        )
        assert response.status_code == 200, response.text
        text = _sse_data(response)["result"]["content"][0]["text"]
        reads.append(json.loads(text))
        assert token not in response.text
        assert hash_token(token) not in response.text
    assert [row["revision"]["workspace_id"] for row in reads] == [
        "dialogue_a",
        "dialogue_b",
        "dialogue_a",
    ]
    for row, target in zip(reads, ("dialogue_a", "dialogue_b", "dialogue_a"), strict=True):
        assert f"key: {target}" in row["definition_yaml"]
    session = job_db.get_studio_chat_session(chat_session)
    assert session["home_workspace_id"] == "dialogue_home"
    identity = authenticate_scoped_token(job_db, token)
    assert identity["id"] == user_id
    assert identity["scoped_workspace_id"] == "dialogue_home"

    job_db.upsert_workspace_member("dialogue_b", user_id, "viewer")
    demoted = _tool_call(
        client,
        token,
        mcp_session,
        "request_run_create",
        {
            "target_workspace_id": "dialogue_b",
            "items": [{"type": "text", "filename": "one.txt", "content": "one"}],
            "idempotency_key": "demoted-target-v1",
        },
        session_id=chat_session,
    )
    assert demoted.status_code == 403

    job_db.delete_workspace_member("dialogue_a", user_id)
    revoked = _tool_call(
        client,
        token,
        mcp_session,
        "get_target_active_workflow",
        {"target_workspace_id": "dialogue_a"},
        session_id=chat_session,
    )
    assert revoked.status_code == 404
    home = _tool_call(
        client,
        token,
        mcp_session,
        "get_active_workflow",
        {"workspace_id": "dialogue_home"},
        session_id=chat_session,
    )
    assert home.status_code == 200, home.text
    home_result = json.loads(_sse_data(home)["result"]["content"][0]["text"])
    assert home_result["revision"]["workspace_id"] == "dialogue_home"
    events = [record.target_audit for record in caplog.records if hasattr(record, "target_audit")]
    assert [
        (event["target_workspace_id"], event["result"], event["status"]) for event in events
    ] == [
        ("dialogue_a", "success", 200),
        ("dialogue_b", "success", 200),
        ("dialogue_a", "success", 200),
        ("dialogue_b", "denied", 403),
        ("dialogue_a", "denied", 404),
    ]
    assert all(event["initiating_user_id"] == user_id for event in events)
    assert all(event["home_workspace_id"] == "dialogue_home" for event in events)
    assert token not in caplog.text
    assert hash_token(token) not in caplog.text
    assert "authorization" not in caplog.text.lower()
    assert "cookie" not in caplog.text.lower()


def test_mcp_transport_200_preserves_downstream_rest_error_in_audit(
    client, job_db, monkeypatch, caplog
) -> None:
    caplog.set_level(logging.INFO, logger="agent_legion.studio_agent_target_audit")
    for workspace_id in ("dialogue_home", "dialogue_target"):
        created = client.post("/api/workspaces", json={"id": workspace_id, "name": workspace_id})
        assert created.status_code == 200, created.text
    _user_id, token = _member_with_token(
        job_db,
        "downstream-error-audit",
        {"dialogue_home": "viewer", "dialogue_target": "viewer"},
    )
    _use_test_loopback(client, monkeypatch)
    mcp_session = _open_session(client, token)

    response = _tool_call(
        client,
        token,
        mcp_session,
        "get_target_action_request",
        {"target_workspace_id": "dialogue_target", "request_id": "unknown-request"},
    )

    assert response.status_code == 200, response.text
    text = _sse_data(response)["result"]["content"][0]["text"]
    assert text.startswith("HTTP 404: ")
    (event,) = [record.target_audit for record in caplog.records if hasattr(record, "target_audit")]
    assert event["operation"] == "get_target_action_request"
    assert event["result"] == "http_error"
    assert event["status"] == 404
    assert token not in caplog.text
    assert hash_token(token) not in caplog.text


def test_target_credentials_cookie_secret_and_digest_stay_out_of_audit_content_and_errors(
    client, job_db, monkeypatch, caplog
) -> None:
    caplog.set_level(logging.INFO, logger="agent_legion.studio_agent_target_audit")
    for workspace_id in ("dialogue_home", "dialogue_target"):
        created = client.post("/api/workspaces", json={"id": workspace_id, "name": workspace_id})
        assert created.status_code == 200, created.text
    secret = "mcp-canary-secret"
    _publish_secret_workflow(job_db, "dialogue_target", secret)
    _user_id, token = _member_with_token(
        job_db,
        "credential-canaries",
        {"dialogue_home": "viewer", "dialogue_target": "editor"},
    )
    cookie = "mcp-canary-cookie"
    authorization = f"Bearer {token}"
    canaries = (token, hash_token(token), cookie, authorization, secret)
    _use_test_loopback(client, monkeypatch)
    mcp_session = _open_session(client, token)

    response = _tool_call(
        client,
        token,
        mcp_session,
        "get_target_active_workflow",
        {"target_workspace_id": "dialogue_target"},
        extra_headers={"Cookie": f"session={cookie}"},
    )
    assert response.status_code == 200, response.text
    content = _sse_data(response)["result"]["content"][0]["text"]
    active = json.loads(content)
    node = next(
        row for row in active["workflow"]["nodes"] if row["key"] == "intake_knowledge_points"
    )
    assert node["config"]["credential"] == {"secret_set": True}
    for canary in canaries:
        assert canary not in response.text
        assert canary not in caplog.text

    error = _tool_call(
        client,
        token,
        mcp_session,
        "get_target_action_request",
        {"target_workspace_id": "dialogue_target", "request_id": "missing"},
        extra_headers={"Cookie": f"session={cookie}"},
    )
    assert error.status_code == 200, error.text
    error_text = _sse_data(error)["result"]["content"][0]["text"]
    assert error_text.startswith("HTTP 404: ")
    for canary in canaries:
        assert canary not in error_text
        assert canary not in caplog.text
