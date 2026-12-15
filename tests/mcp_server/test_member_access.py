"""Event-loop and authorization-order checks for HTTP MCP member access."""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from server.app.mcp_server import member_access
from server.app.mcp_server.member_access import handle_member_request

pytestmark = pytest.mark.no_db

_MEMBER = {"id": "7", "role": "member", "scoped_workspace_id": "home"}
_TOOL_CALL = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "request_run_create", "arguments": {}},
}


class _MemberDb:
    def __init__(self, *, session: dict[str, Any] | None = None, role: str | None = "editor"):
        self.session = session
        self.role = role

    def get_studio_chat_session(self, session_id: str) -> dict[str, Any] | None:
        return self.session

    def get_workspace_role(self, workspace_id: str, user_id: str) -> str | None:
        return self.role


async def _handle(
    job_db: Any,
    user: dict[str, Any],
    payload: dict[str, Any],
    *,
    session_id: str | None = None,
    events: list[str] | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    reached_tool: list[str] = []
    sent: list[dict[str, Any]] = []

    async def app(scope, receive, send) -> None:
        reached_tool.append("tool")
        if events is not None:
            events.append("tool")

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


@pytest.mark.parametrize("blocked_query", ["session", "workspace"])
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
            job_db.get_workspace_role.side_effect = lambda workspace_id, user_id: (
                block_query() or "editor"
            )
            session_id = None

        async def independent_task() -> None:
            await query_started.wait()
            events.append("independent")
            independent_ran.set()

        request = asyncio.create_task(
            _handle(job_db, _MEMBER, _TOOL_CALL, session_id=session_id, events=events)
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
        "params": {"name": tool_name, "arguments": {}},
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
