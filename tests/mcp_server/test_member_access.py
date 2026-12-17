"""Event-loop and authorization-order checks for HTTP MCP member access."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from server.app.auth.sessions import hash_token
from server.app.mcp_server import member_access
from server.app.mcp_server.cross_workspace_authoring_tool_names import (
    TARGET_AUTHORING_REQUEST_TOOL_NAMES,
)
from server.app.mcp_server.member_access import handle_member_request
from server.app.mcp_server.tool_names import AGENT_LEGION_MCP_TOOL_NAMES

pytestmark = pytest.mark.no_db

_MEMBER = {"id": "7", "role": "member", "scoped_workspace_id": "home"}
_TOOL_CALL = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "request_run_create", "arguments": {"target_workspace_id": "home"}},
}


class _MemberDb:
    def __init__(
        self,
        *,
        session: dict[str, Any] | None = None,
        role: str | None = "editor",
        roles: dict[str, str | None] | None = None,
    ):
        self.session = session
        self.role = role
        self.roles = roles
        self.role_queries: list[str] = []

    def get_studio_chat_session(self, session_id: str) -> dict[str, Any] | None:
        return self.session

    def get_workspace_role(self, workspace_id: str, user_id: str) -> str | None:
        self.role_queries.append(workspace_id)
        return self.roles.get(workspace_id) if self.roles is not None else self.role


async def _handle(
    job_db: Any,
    user: dict[str, Any],
    payload: dict[str, Any],
    *,
    session_id: str | None = None,
    events: list[str] | None = None,
    on_tool: Any = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    reached_tool: list[str] = []
    sent: list[dict[str, Any]] = []

    async def app(scope, receive, send) -> None:
        reached_tool.append("tool")
        if events is not None:
            events.append("tool")
        if on_tool is not None:
            on_tool()

    async def receive() -> dict[str, Any]:
        return {
            "type": "http.request",
            "body": json.dumps(payload).encode(),
            "more_body": False,
        }

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await handle_member_request(
        app,
        job_db,
        {"type": "http", "method": "POST", "headers": []},
        receive,
        send,
        user,
        session_id,
    )
    return reached_tool, sent


def _assert_error(sent: list[dict[str, Any]], status: int, detail: str) -> None:
    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == status
    assert sent[1]["type"] == "http.response.body"
    assert json.loads(sent[1]["body"]) == {
        "detail": detail,
        "code": "studio_agent_member_forbidden",
    }


@pytest.mark.parametrize("blocked_query", ["session", "workspace", "target"])
def test_blocking_member_queries_do_not_block_independent_async_tasks(blocked_query: str) -> None:
    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        query_started = asyncio.Event()
        independent_ran = asyncio.Event()
        release_query = threading.Event()
        events: list[str] = []

        def block_query() -> None:
            events.append("query-started")
            loop.call_soon_threadsafe(query_started.set)
            # The bounded wait only unblocks a regressed inline implementation;
            # correctness is determined solely by task and event ordering.
            release_query.wait(timeout=5)
            events.append("query-finished")

        job_db = Mock()
        if blocked_query == "session":
            job_db.get_studio_chat_session.side_effect = lambda session_id: (
                block_query()
                or {"user_id": "7", "workspace_id": "home", "home_workspace_id": "home"}
            )
            job_db.get_workspace_role.return_value = "editor"
            session_id = "session-1"
        else:
            blocked_workspace = "home" if blocked_query == "workspace" else "target"

            def role_query(workspace_id, user_id):
                if workspace_id == blocked_workspace:
                    block_query()
                return "editor"

            job_db.get_workspace_role.side_effect = role_query
            session_id = None

        async def independent_task() -> None:
            await query_started.wait()
            events.append("independent")
            independent_ran.set()

        request = asyncio.create_task(
            _handle(job_db, _MEMBER, _target_call(), session_id=session_id, events=events)
        )
        independent = asyncio.create_task(independent_task())
        try:
            await asyncio.wait_for(independent_ran.wait(), timeout=10)
            assert events == ["query-started", "independent"]
            assert not request.done()
        finally:
            release_query.set()
            await asyncio.gather(request, independent)

        assert events == ["query-started", "independent", "query-finished", "tool"]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("user", "payload"),
    [
        ({"id": "7", "role": "admin"}, _TOOL_CALL),
        (_MEMBER, {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}),
    ],
)
def test_admin_and_non_tool_fast_paths_skip_member_queries(user, payload, monkeypatch) -> None:
    job_db = Mock()
    job_db.get_studio_chat_session.side_effect = AssertionError("unexpected session query")
    job_db.get_workspace_role.side_effect = AssertionError("unexpected workspace query")
    run_sync = AsyncMock(side_effect=AssertionError("fast path entered a worker thread"))
    monkeypatch.setattr(member_access.anyio.to_thread, "run_sync", run_sync)

    reached_tool, sent = asyncio.run(_handle(job_db, user, payload, session_id="session-1"))

    assert reached_tool == ["tool"]
    assert sent == []
    run_sync.assert_not_awaited()


@pytest.mark.parametrize(
    ("role", "tool_name", "expected_error"),
    [
        ("viewer", "get_active_workflow", None),
        ("viewer", "request_run_create", (403, "Insufficient workspace role")),
        ("viewer", "request_node_prompt_save", (403, "Insufficient workspace role")),
        ("editor", "request_run_create", None),
        ("editor", "request_shared_materials_save", None),
        ("editor", "save_workflow_draft", (403, "Insufficient workspace role")),
    ],
)
def test_member_role_and_error_mapping_is_unchanged(role, tool_name, expected_error) -> None:
    payload = {
        **_TOOL_CALL,
        "params": {"name": tool_name, "arguments": {"target_workspace_id": "home"}},
    }

    reached_tool, sent = asyncio.run(_handle(_MemberDb(role=role), _MEMBER, payload))

    if expected_error is None:
        assert reached_tool == ["tool"]
        assert sent == []
    else:
        assert reached_tool == []
        _assert_error(sent, *expected_error)


@pytest.mark.parametrize(
    ("session_id", "session", "workspace_id", "role", "expected_error"),
    [
        ("missing", None, "home", "editor", (404, "Chat session not found")),
        (
            "foreign",
            {"user_id": "999", "workspace_id": "home", "home_workspace_id": "home"},
            "home",
            "editor",
            (404, "Chat session not found"),
        ),
        (
            "other-workspace",
            {"user_id": "7", "workspace_id": "other", "home_workspace_id": "other"},
            "home",
            "editor",
            (404, "Chat session not found"),
        ),
        (
            None,
            None,
            "",
            "editor",
            (403, "Studio member tool access requires a workspace binding"),
        ),
        (None, None, "home", None, (404, "Workspace not found")),
    ],
)
def test_session_and_workspace_errors_still_precede_tool_execution(
    session_id, session, workspace_id, role, expected_error
) -> None:
    user = {**_MEMBER, "scoped_workspace_id": workspace_id}

    reached_tool, sent = asyncio.run(
        _handle(_MemberDb(session=session, role=role), user, _TOOL_CALL, session_id=session_id)
    )

    assert reached_tool == []
    _assert_error(sent, *expected_error)


def _target_call(name: str = "request_run_create", target: Any = "target") -> dict[str, Any]:
    return {
        **_TOOL_CALL,
        "params": {"name": name, "arguments": {"target_workspace_id": target}},
    }


@pytest.mark.parametrize(
    ("home_role", "target_role", "tool_name", "expected_error"),
    [
        ("viewer", "editor", "request_run_create", None),
        ("viewer", "editor", "request_workflow_draft_save", None),
        ("editor", "viewer", "request_run_create", (403, "Insufficient workspace role")),
        ("viewer", "viewer", "request_run_create", (403, "Insufficient workspace role")),
        ("viewer", "viewer", "get_target_active_workflow", None),
        ("editor", "viewer", "get_target_active_workflow", None),
        ("viewer", "editor", "get_target_active_workflow", None),
    ],
)
def test_explicit_target_tools_use_the_live_target_role_not_the_home_role(
    home_role, target_role, tool_name, expected_error
) -> None:
    job_db = _MemberDb(roles={"home": home_role, "target": target_role})

    reached_tool, sent = asyncio.run(_handle(job_db, _MEMBER, _target_call(tool_name)))

    assert job_db.role_queries == ["home", "target"]
    if expected_error is None:
        assert reached_tool == ["tool"]
        assert sent == []
    else:
        assert reached_tool == []
        _assert_error(sent, *expected_error)


@pytest.mark.parametrize("target_role", [None])
@pytest.mark.parametrize("target", ["unknown", "non-member"])
def test_unknown_and_non_member_targets_share_the_same_404(target, target_role) -> None:
    job_db = _MemberDb(roles={"home": "editor", target: target_role})

    reached_tool, sent = asyncio.run(_handle(job_db, _MEMBER, _target_call(target=target)))

    assert reached_tool == []
    _assert_error(sent, 404, "Workspace not found")


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"target_workspace_id": None},
        {"target_workspace_id": 7},
        {"target_workspace_id": ""},
        {"target_workspace_id": " \t"},
    ],
)
def test_explicit_target_argument_is_required_and_fail_closed(arguments) -> None:
    job_db = _MemberDb(roles={"home": "editor"})
    payload = {
        **_TOOL_CALL,
        "params": {"name": "get_target_active_workflow", "arguments": arguments},
    }

    reached_tool, sent = asyncio.run(_handle(job_db, _MEMBER, payload))

    assert reached_tool == []
    assert job_db.role_queries == ["home"]
    _assert_error(sent, 403, "Explicit target workspace is required")


@pytest.mark.parametrize("target", ["bad\x00id", "bad\nid", "bad\x7fid"])
def test_target_control_characters_are_404_before_target_membership_sql(target) -> None:
    job_db = _MemberDb(roles={"home": "editor"})

    reached_tool, sent = asyncio.run(_handle(job_db, _MEMBER, _target_call(target=target)))

    assert reached_tool == []
    assert job_db.role_queries == ["home"]
    _assert_error(sent, 404, "Workspace not found")


def test_target_audit_uses_current_session_home_for_unbound_token(caplog) -> None:
    from server.app.mcp_server import target_audit

    caplog.set_level(logging.INFO, logger="agent_legion.studio_agent_target_audit")
    user = {**_MEMBER, "scoped_workspace_id": None}
    session = {"user_id": "7", "workspace_id": "origin", "home_workspace_id": "current-home"}
    job_db = _MemberDb(
        session=session,
        roles={"current-home": "viewer", "target": "editor"},
    )

    reached, sent = asyncio.run(
        _handle(
            job_db,
            user,
            _target_call(),
            session_id="session-1",
            on_tool=lambda: target_audit.record_target_rest_result(200),
        )
    )

    assert reached == ["tool"] and sent == []
    assert job_db.role_queries == ["current-home", "target"]
    (event,) = _audit_records(caplog)
    assert event["home_workspace_id"] == "current-home"


def test_malformed_tool_name_is_denied_without_audit_type_error() -> None:
    payload = {
        **_TOOL_CALL,
        "params": {"name": ["get_target_active_workflow"], "arguments": {}},
    }

    reached, sent = asyncio.run(_handle(_MemberDb(role="editor"), _MEMBER, payload))

    assert reached == []
    _assert_error(sent, 403, "Insufficient workspace role")


def test_target_audit_json_escapes_log_injection_characters(caplog) -> None:
    caplog.set_level(logging.INFO, logger="agent_legion.studio_agent_target_audit")
    target = "bad\nAuthorization: forged"

    reached, sent = asyncio.run(
        _handle(_MemberDb(roles={"home": "editor"}), _MEMBER, _target_call(target=target))
    )

    assert reached == []
    _assert_error(sent, 404, "Workspace not found")
    (record,) = [row for row in caplog.records if hasattr(row, "target_audit")]
    assert "bad\\nAuthorization: forged" in record.getMessage()
    assert "bad\nAuthorization: forged" not in record.getMessage()


def test_unclassified_future_target_tool_cannot_fall_back_to_home_role(monkeypatch) -> None:
    monkeypatch.setattr(
        member_access,
        "_MEMBER_READ_TOOLS",
        member_access._MEMBER_READ_TOOLS | {"get_target_future"},
    )
    job_db = _MemberDb(roles={"home": "editor", "target": "editor"})

    reached_tool, sent = asyncio.run(_handle(job_db, _MEMBER, _target_call("get_target_future")))

    assert reached_tool == []
    assert job_db.role_queries == ["home"]
    _assert_error(sent, 403, "Insufficient workspace role")


def test_explicit_target_and_legacy_home_tool_sets_are_closed_and_complete() -> None:
    assert member_access._TARGET_TOOL_NAMES.isdisjoint(member_access._HOME_TOOL_NAMES)
    assert (
        member_access._TARGET_TOOL_NAMES | member_access._HOME_TOOL_NAMES
        == AGENT_LEGION_MCP_TOOL_NAMES
    )
    assert member_access._TARGET_REQUEST_TOOL_NAMES <= member_access._TARGET_TOOL_NAMES
    assert TARGET_AUTHORING_REQUEST_TOOL_NAMES <= member_access._TARGET_REQUEST_TOOL_NAMES


def _audit_records(caplog) -> list[dict[str, Any]]:
    return [record.target_audit for record in caplog.records if hasattr(record, "target_audit")]


def test_target_audit_success_and_denial_have_only_allowlisted_fields(caplog) -> None:
    from server.app.mcp_server import target_audit

    caplog.set_level(logging.INFO, logger="agent_legion.studio_agent_target_audit")
    canary = "mcp-canary-secret"
    payload = _target_call()
    payload["params"]["arguments"].update(
        {"items": [{"type": "text", "filename": "secret.txt", "content": canary}]}
    )
    allowed_db = _MemberDb(roles={"home": "viewer", "target": "editor"})
    reached, _ = asyncio.run(
        _handle(
            allowed_db,
            _MEMBER,
            payload,
            on_tool=lambda: target_audit.record_target_rest_result(200),
        )
    )
    denied_db = _MemberDb(roles={"home": "editor", "target": "viewer"})
    denied, sent = asyncio.run(_handle(denied_db, _MEMBER, payload))

    assert reached == ["tool"] and denied == []
    _assert_error(sent, 403, "Insufficient workspace role")
    events = _audit_records(caplog)
    assert [event["result"] for event in events] == ["success", "denied"]
    assert [event["status"] for event in events] == [200, 403]
    assert all(
        set(event)
        == {
            "initiating_user_id",
            "home_workspace_id",
            "target_workspace_id",
            "operation",
            "result",
            "status",
        }
        for event in events
    )
    assert all(event["initiating_user_id"] == "7" for event in events)
    assert all(event["home_workspace_id"] == "home" for event in events)
    assert all(event["target_workspace_id"] == "target" for event in events)
    assert all(event["operation"] == "request_run_create" for event in events)
    assert canary not in caplog.text
    assert "Authorization" not in caplog.text
    assert "cookie" not in caplog.text.lower()


def test_target_audit_includes_session_denial(caplog) -> None:
    caplog.set_level(logging.INFO, logger="agent_legion.studio_agent_target_audit")

    reached, sent = asyncio.run(
        _handle(_MemberDb(session=None), _MEMBER, _target_call(), session_id="missing")
    )

    assert reached == []
    _assert_error(sent, 404, "Chat session not found")
    (event,) = _audit_records(caplog)
    assert event["target_workspace_id"] == "target"
    assert event["result"] == "denied" and event["status"] == 404


def test_tool_client_audit_uses_rest_status_and_omits_body_token_and_network_error(
    caplog, monkeypatch
) -> None:
    from server.app.mcp_server import target_audit
    from server.app.mcp_server.config import McpServerConfig
    from server.app.mcp_server.tool_client import ToolClient

    caplog.set_level(logging.INFO, logger="agent_legion.studio_agent_target_audit")
    token = "mcp-canary-token"
    body_secret = "mcp-canary-response-secret"
    network_secret = "mcp-canary-network-secret"

    class RestClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, method, url, json=None, headers=None):
            return SimpleNamespace(status_code=404, text=body_secret)

    monkeypatch.setattr("server.app.mcp_server.tool_client.httpx.AsyncClient", RestClient)

    async def rest_call() -> str:
        with target_audit.target_audit_scope(
            initiating_user_id="7",
            home_workspace_id="home",
            target_workspace_id="target",
            operation="get_target_action_request",
        ):
            client = ToolClient(McpServerConfig(api_base="http://test", token=token))
            return await client.call("GET", "/target-workspaces/target/action-requests/missing")

    assert asyncio.run(rest_call()) == f"HTTP 404: {body_secret}"

    class FailingClient(RestClient):
        async def request(self, method, url, json=None, headers=None):
            raise httpx.ConnectError(network_secret)

    monkeypatch.setattr("server.app.mcp_server.tool_client.httpx.AsyncClient", FailingClient)
    assert asyncio.run(rest_call()).startswith("request failed: ")

    events = _audit_records(caplog)
    assert [(event["result"], event["status"]) for event in events] == [
        ("http_error", 404),
        ("request_failed", "network_error"),
    ]
    for canary in (token, body_secret, network_secret):
        assert canary not in caplog.text
    assert hash_token(token) not in caplog.text


def test_target_audit_context_is_isolated_across_concurrent_calls(caplog) -> None:
    from server.app.mcp_server import target_audit

    caplog.set_level(logging.INFO, logger="agent_legion.studio_agent_target_audit")

    async def scenario() -> None:
        b_recorded = asyncio.Event()

        async def call(target: str, status: int) -> None:
            scope = {"state": {}}
            with target_audit.target_audit_scope(
                initiating_user_id="7",
                home_workspace_id="home",
                target_workspace_id=target,
                operation="get_target_active_workflow",
                scope=scope,
            ):
                target_audit.activate_target_audit(scope)
                if target == "a":
                    await b_recorded.wait()
                else:
                    b_recorded.set()
                target_audit.record_target_rest_result(status)

        await asyncio.gather(call("a", 200), call("b", 404))

    asyncio.run(scenario())

    events = _audit_records(caplog)
    assert [(event["target_workspace_id"], event["status"]) for event in events] == [
        ("b", 404),
        ("a", 200),
    ]
    assert [event["result"] for event in events] == ["http_error", "success"]
