"""Adversarial member staging checks for both MCP transports."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from server.app.auth.scoped_tokens import authenticate_scoped_token, mint_scoped_token
from server.app.mcp_server import local_files
from server.app.mcp_server.config import SESSION_ID_HEADER, McpServerConfig
from server.app.mcp_server.member_access import authorize_local_staging
from server.app.mcp_server.server import create_mcp_server
from server.app.mcp_server.tool_client import ToolClient

_WORKSPACE = "member-staging"
_TOOLS_PREFIX = "/api/studio-agent/tools"
_STAGING_ERROR = "Local staging is unavailable to workspace members"
_ACCEPT = {"Accept": "application/json, text/event-stream", "Host": "127.0.0.1:8000"}
_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "staging-test", "version": "1"},
    },
}
_TOOL_CASES = (
    ("get_node_code", {"node_key": "start", "output_path": "never-node.json"}),
    (
        "get_skill",
        {"skill_key": f"{_WORKSPACE}/skill", "output_path": "never-skill.json"},
    ),
    ("get_shared_materials", {"output_path": "never-shared.json"}),
    ("get_preview_panel", {"output_path": "never-preview.json"}),
    (
        "save_skill_version",
        {
            "skill_key": f"{_WORKSPACE}/skill",
            "new_tag": "v2",
            "message": "forbidden",
            "files_path": "never-skill-input.json",
        },
    ),
    ("save_shared_materials", {"files_path": "never-shared-input.json"}),
    (
        "save_skill_version",
        {
            "skill_key": f"{_WORKSPACE}/skill",
            "new_tag": "v2",
            "message": "forbidden",
            "files": [{"path": "SKILL.md", "file_path": "never-skill.md"}],
        },
    ),
    (
        "save_shared_materials",
        {"files": [{"path": "map.json", "file_path": "never-map.json"}]},
    ),
    ("save_node_code_draft", {"node_key": "start", "code_path": "never-code.py"}),
    ("save_preview_panel_draft", {"html_path": "never-panel.html"}),
)


def _post(client, token: str, payload: dict, *, mcp_session: str | None, chat_session: str):
    headers = {
        "Authorization": f"Bearer {token}",
        SESSION_ID_HEADER: chat_session,
        **_ACCEPT,
    }
    if mcp_session is not None:
        headers["Mcp-Session-Id"] = mcp_session
    return client.post("/api/studio-agent/mcp", json=payload, headers=headers)


def _open_http_session(client, token: str, chat_session: str) -> str:
    response = _post(
        client,
        token,
        _INITIALIZE,
        mcp_session=None,
        chat_session=chat_session,
    )
    assert response.status_code == 200, response.text
    mcp_session = response.headers["mcp-session-id"]
    notified = _post(
        client,
        token,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        mcp_session=mcp_session,
        chat_session=chat_session,
    )
    assert notified.status_code == 202, notified.text
    return mcp_session


def _forbid_local_boundaries(monkeypatch) -> None:
    def reached(name):
        def boundary(*args, **kwargs):
            raise AssertionError(f"REACHED_{name}")

        return boundary

    monkeypatch.setattr(local_files, "_export", reached("EXPORT"))
    monkeypatch.setattr(local_files, "_load_files", reached("LOAD_FILES"))
    monkeypatch.setattr(local_files, "read_text", reached("READ_TEXT"))


@pytest.mark.parametrize("transport", ["stdio", "http"])
@pytest.mark.parametrize("member_role", ["viewer", "editor"])
@pytest.mark.parametrize("identity_kind", ["member", "demoted_admin"])
def test_member_tokens_never_reach_local_staging(
    client, job_db, tmp_path, monkeypatch, transport, member_role, identity_kind
) -> None:
    job_db.create_workspace("Member staging", workspace_id=_WORKSPACE)
    initial_role = "admin" if identity_kind == "demoted_admin" else "member"
    user = job_db.create_user(f"{identity_kind}-{transport}-{member_role}", role=initial_role)
    user_id = str(user["id"])
    token = mint_scoped_token(
        job_db,
        user_id,
        origin="user" if identity_kind == "demoted_admin" else "run",
        workspace_id=None if identity_kind == "demoted_admin" else _WORKSPACE,
    )
    chat_session = job_db.create_studio_chat_session(_WORKSPACE, user_id, "agent-x")
    server = create_mcp_server(McpServerConfig("http://backend", token))
    mcp_session = _open_http_session(client, token, chat_session) if transport == "http" else None

    if identity_kind == "demoted_admin":
        job_db.update_user(user_id, role="member")
    job_db.upsert_workspace_member(_WORKSPACE, user_id, member_role)
    headers = {"Authorization": f"Bearer {token}"}
    identity = client.get("/api/auth/me", headers=headers)
    assert identity.status_code == 200
    assert identity.json()["user"]["role"] == "member"
    readable = client.get(
        f"{_TOOLS_PREFIX}/workspaces/{_WORKSPACE}/workflow/active", headers=headers
    )
    assert readable.status_code == 200, readable.text

    calls: list[tuple[str, str, str]] = []

    async def loopback(
        self,
        method: str,
        path: str,
        body=None,
        *,
        timeout=None,
        api_prefix=_TOOLS_PREFIX,
    ):
        del timeout
        calls.append((method, api_prefix, path))
        if method != "GET":
            raise AssertionError(f"denied tool reached business write: {method} {path}")
        if api_prefix == "/api" or path.endswith("/workflow/active"):
            response = client.request(method, api_prefix + path, json=body, headers=self._headers)
            return (
                response.text
                if response.is_success
                else f"HTTP {response.status_code}: {response.text}"
            )
        return json.dumps({"member_readable": True})

    monkeypatch.setattr(ToolClient, "call", loopback)
    _forbid_local_boundaries(monkeypatch)
    monkeypatch.chdir(tmp_path)

    for index, (name, arguments) in enumerate(_TOOL_CASES, 10):
        arguments = {"workspace_id": _WORKSPACE, **arguments}
        if transport == "stdio":
            with pytest.raises(ToolError, match=_STAGING_ERROR):
                asyncio.run(server.call_tool(name, arguments))
        else:
            response = _post(
                client,
                token,
                {
                    "jsonrpc": "2.0",
                    "id": index,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                },
                mcp_session=str(mcp_session),
                chat_session=chat_session,
            )
            assert response.status_code == 403, (name, response.text)
            assert response.json()["code"] == "studio_agent_member_forbidden"

    assert all(method == "GET" for method, _, _ in calls)
    if transport == "stdio":
        assert sum(
            api_prefix == "/api" and path == "/auth/me" for _, api_prefix, path in calls
        ) == len(_TOOL_CASES)
    assert not (tmp_path / "data" / "studio-mcp-files").exists()


@pytest.mark.parametrize("transport", ["stdio", "http"])
def test_admin_local_export_still_succeeds_on_both_transports(
    client, job_db, tmp_path, monkeypatch, transport
) -> None:
    job_db.create_workspace("Member staging", workspace_id=_WORKSPACE)
    user = job_db.create_user(f"staging-admin-{transport}", role="admin")
    user_id = str(user["id"])
    token = mint_scoped_token(job_db, user_id, origin="user")
    chat_session = job_db.create_studio_chat_session(_WORKSPACE, user_id, "agent-x")
    server = create_mcp_server(McpServerConfig("http://backend", token))
    mcp_session = _open_http_session(client, token, chat_session) if transport == "http" else None
    payload = {"member_readable": True}
    identity_calls = 0

    async def loopback(self, method: str, path: str, body=None, **kwargs):
        nonlocal identity_calls
        api_prefix = kwargs.get("api_prefix", _TOOLS_PREFIX)
        if api_prefix == "/api":
            identity_calls += 1
            assert (method, path) == ("GET", "/auth/me")
            raw_token = self._headers["Authorization"].removeprefix("Bearer ")
            current = authenticate_scoped_token(job_db, raw_token)
            assert current is not None
            return json.dumps({"user": {"role": current["role"]}})
        assert method == "GET"
        return json.dumps(payload)

    monkeypatch.setattr(ToolClient, "call", loopback)
    monkeypatch.chdir(tmp_path)
    arguments = {
        "workspace_id": _WORKSPACE,
        "node_key": "start",
        "output_path": "admin-node.json",
    }
    if transport == "stdio":
        blocks = asyncio.run(server.call_tool("get_node_code", arguments))
        text = "".join(block.text for block in blocks if block.type == "text")
    else:
        response = _post(
            client,
            token,
            {
                "jsonrpc": "2.0",
                "id": 30,
                "method": "tools/call",
                "params": {"name": "get_node_code", "arguments": arguments},
            },
            mcp_session=str(mcp_session),
            chat_session=chat_session,
        )
        assert response.status_code == 200, response.text
        envelope = next(
            json.loads(line[len("data:") :])
            for line in response.text.splitlines()
            if line.startswith("data:")
        )
        text = envelope["result"]["content"][0]["text"]
    receipt = json.loads(text)
    exported = Path(receipt["output_path"])
    assert json.loads(exported.read_text(encoding="utf-8")) == payload
    assert identity_calls == 1


@pytest.mark.parametrize("workspace_id", [_WORKSPACE, "unknown-staging"])
@pytest.mark.parametrize("source_kind", ["output_path", "code_path"])
def test_stdio_nonmember_and_unknown_keep_existing_404(
    client, job_db, monkeypatch, workspace_id, source_kind
) -> None:
    job_db.create_workspace("Member staging", workspace_id=_WORKSPACE)
    user = job_db.create_user("staging-nonmember", role="member")
    token = mint_scoped_token(job_db, str(user["id"]), origin="user")
    server = create_mcp_server(McpServerConfig("http://backend", token))
    calls: list[str] = []

    async def loopback(self, method: str, path: str, body=None, **kwargs):
        api_prefix = kwargs.get("api_prefix", _TOOLS_PREFIX)
        calls.append(api_prefix + path)
        response = client.request(method, api_prefix + path, json=body, headers=self._headers)
        return (
            response.text
            if response.is_success
            else f"HTTP {response.status_code}: {response.text}"
        )

    monkeypatch.setattr(ToolClient, "call", loopback)
    _forbid_local_boundaries(monkeypatch)
    arguments = {"workspace_id": workspace_id, "node_key": "start"}
    if source_kind == "output_path":
        blocks = asyncio.run(
            server.call_tool("get_node_code", {**arguments, "output_path": "never.json"})
        )
        result = "".join(block.text for block in blocks if block.type == "text")
        assert result.startswith("HTTP 404:")
    else:
        with pytest.raises(ToolError, match="404"):
            asyncio.run(
                server.call_tool("save_node_code_draft", {**arguments, "code_path": "never.py"})
            )
    assert not any(path.startswith("/api/auth/me") for path in calls)


@pytest.mark.parametrize(
    ("payload", "admin"),
    [
        ('{"user":{"role":"admin"}}', True),
        ('{"user":{"role":"member"}}', False),
        ("{}", False),
        ("not-json", False),
        ("HTTP 401: expired", False),
        ("request failed: unavailable", False),
    ],
)
def test_local_staging_identity_probe_is_fail_closed(payload, admin) -> None:
    client = Mock()
    client.call = AsyncMock(return_value=payload)
    if admin:
        asyncio.run(authorize_local_staging(client))
    else:
        with pytest.raises(PermissionError, match=_STAGING_ERROR):
            asyncio.run(authorize_local_staging(client))
    client.call.assert_awaited_once_with("GET", "/auth/me", api_prefix="/api")
