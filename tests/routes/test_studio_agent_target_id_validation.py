"""Unicode validation at explicit-target REST and HTTP MCP boundaries."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi import HTTPException

from server.app.auth.scoped_tokens import mint_scoped_token
from server.app.mcp_server.tool_client import ToolClient
from server.app.routes.studio_agent_action_requests import require_studio_agent_target_editor
from server.app.routes.studio_agent_cross_workspace_tools import (
    require_studio_agent_target_workspace,
)

HOME = "unicode-home"
TARGET = "unicode-target"
MCP_URL = "/api/studio-agent/mcp"
AUDIT_LOGGER = "agent_legion.studio_agent_target_audit"
AUDIT_FIELDS = {
    "initiating_user_id",
    "home_workspace_id",
    "target_workspace_id",
    "operation",
    "result",
    "status",
}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "unicode-test", "version": "1"},
    },
}


@pytest.fixture
def member_token(client, job_db) -> tuple[str, str]:
    for workspace_id in (HOME, TARGET):
        response = client.post("/api/workspaces", json={"id": workspace_id, "name": workspace_id})
        assert response.status_code == 200, response.text
    user_id = str(
        job_db.create_user("unicode-target-member", password_hash=None, role="member")["id"]
    )
    job_db.upsert_workspace_member(HOME, user_id, "viewer")
    job_db.upsert_workspace_member(TARGET, user_id, "editor")
    return user_id, mint_scoped_token(job_db, user_id, workspace_id=HOME)


def _request(job_db):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(job_db=job_db)))


@pytest.mark.parametrize(
    "guard", [require_studio_agent_target_workspace, require_studio_agent_target_editor]
)
@pytest.mark.parametrize("target", ["bad\x00id", "bad\x7fid", "bad\ud800id", "bad\udfffid"])
def test_rest_target_guards_reject_invalid_ids_before_any_membership_query(
    guard, target, member_token, job_db, monkeypatch
) -> None:
    user_id, _token = member_token
    user = {"id": user_id, "role": "member", "actor_scope": "studio_agent"}

    def unexpected_query(*args):
        raise AssertionError(f"membership query reached for {target!r}: {args}")

    monkeypatch.setattr(job_db, "get_workspace", unexpected_query)
    monkeypatch.setattr(job_db, "get_workspace_role", unexpected_query)

    with pytest.raises(HTTPException) as raised:
        guard(target, _request(job_db), user)

    assert raised.value.status_code == 404
    assert raised.value.detail == "Workspace not found"


@pytest.mark.parametrize("separator", ["\u0085", "\u2028", "\u2029"])
def test_real_rest_unicode_targets_keep_unknown_404_for_read_and_write_guards(
    separator, client, member_token
) -> None:
    _user_id, token = member_token
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    target = f"unknown{separator}workspace"
    encoded = quote(target, safe="")

    read = scoped.get(f"/api/studio-agent/tools/target-workspaces/{encoded}/workflow/active")
    write = scoped.post(
        f"/api/studio-agent/tools/target-workspaces/{encoded}/action-requests",
        json={
            "action": {
                "kind": "run_create",
                "items": [{"type": "text", "filename": "one.txt", "content": "one"}],
            },
            "idempotency_key": f"unicode-{ord(separator)}",
        },
    )

    for response in (read, write):
        assert response.status_code == 404, response.text
        assert response.json() == {"detail": "Workspace not found"}


def _post(client, token: str, payload: dict, *, mcp_session: str | None = None):
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Host": "127.0.0.1:8000",
    }
    if mcp_session is not None:
        headers["Mcp-Session-Id"] = mcp_session
    return client.post(
        MCP_URL,
        content=json.dumps(payload, ensure_ascii=True).encode("ascii"),
        headers=headers,
    )


def _open_mcp_session(client, token: str) -> str:
    response = _post(client, token, INITIALIZE)
    assert response.status_code == 200, response.text
    mcp_session = response.headers["mcp-session-id"]
    initialized = _post(
        client,
        token,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        mcp_session=mcp_session,
    )
    assert initialized.status_code == 202, initialized.text
    return mcp_session


def _target_call(client, token: str, mcp_session: str, target: str):
    return _post(
        client,
        token,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "get_target_active_workflow",
                "arguments": {"target_workspace_id": target},
            },
        },
        mcp_session=mcp_session,
    )


def _one_audit(caplog):
    (record,) = [row for row in caplog.records if hasattr(row, "target_audit")]
    message = record.getMessage()
    assert len(message.splitlines()) == 1
    message.encode("utf-8")
    assert set(record.target_audit) == AUDIT_FIELDS
    assert "payload" not in record.target_audit
    assert "secret" not in record.target_audit
    return record, message


@pytest.mark.parametrize("separator", ["\u0085", "\u2028", "\u2029"])
def test_real_mcp_line_separators_cannot_inject_audit_continuation(
    separator, client, member_token, monkeypatch, caplog
) -> None:
    caplog.set_level(logging.INFO, logger=AUDIT_LOGGER)
    _user_id, token = member_token

    async def unexpected_call(*args, **kwargs):
        raise AssertionError("denied target reached ToolClient REST")

    monkeypatch.setattr(ToolClient, "call", unexpected_call)
    mcp_session = _open_mcp_session(client, token)
    target = f"bad{separator}Authorization: forged"

    response = _target_call(client, token, mcp_session, target)

    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Workspace not found"
    record, message = _one_audit(caplog)
    assert record.target_audit["target_workspace_id"] == target
    assert record.target_audit["result"] == "denied"
    assert record.target_audit["status"] == 404
    assert separator not in message
    assert f"\\u{ord(separator):04x}" in message


@pytest.mark.parametrize("surrogate", ["\ud800", "\udfff"])
def test_real_mcp_lone_surrogate_is_404_with_single_line_utf8_audit(
    surrogate, client, member_token, monkeypatch, caplog
) -> None:
    caplog.set_level(logging.INFO, logger=AUDIT_LOGGER)
    _user_id, token = member_token

    async def unexpected_call(*args, **kwargs):
        raise AssertionError("malformed target reached ToolClient REST")

    monkeypatch.setattr(ToolClient, "call", unexpected_call)
    mcp_session = _open_mcp_session(client, token)

    response = _target_call(client, token, mcp_session, f"bad{surrogate}id")

    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Workspace not found"
    record, message = _one_audit(caplog)
    assert record.target_audit["target_workspace_id"] is None
    assert record.target_audit["result"] == "denied"
    assert record.target_audit["status"] == 404
    assert surrogate not in message


def test_real_mcp_admin_lone_surrogate_is_also_fail_closed(
    client, job_db, monkeypatch, caplog
) -> None:
    caplog.set_level(logging.INFO, logger=AUDIT_LOGGER)
    admin_id = str(
        job_db.create_user("unicode-target-admin", password_hash=None, role="admin")["id"]
    )
    token = mint_scoped_token(job_db, admin_id, workspace_id=HOME)

    async def unexpected_call(*args, **kwargs):
        raise AssertionError("admin malformed target reached ToolClient REST")

    monkeypatch.setattr(ToolClient, "call", unexpected_call)
    mcp_session = _open_mcp_session(client, token)

    response = _target_call(client, token, mcp_session, "bad\ud800id")

    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Workspace not found"
    record, message = _one_audit(caplog)
    assert record.target_audit["target_workspace_id"] is None
    assert record.target_audit["result"] == "denied"
    assert record.target_audit["status"] == 404
    assert message.isascii()
