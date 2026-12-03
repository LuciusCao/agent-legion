"""Studio chat route contract tests (phase 3 chunk 4, ACP conversation API)."""

from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path

import pytest

from tests.helpers import wait_for_predicate

FAKE_AGENT = Path(__file__).resolve().parents[1] / "helpers" / "fake_acp_agent.py"
CSRF = {"x-agent-legion-request": "1"}

# Sessions created through _create_session during the current test, drained by
# the autouse cleanup below.
_CREATED_SESSIONS: list[tuple[str, str]] = []


@pytest.fixture(autouse=True)
def _close_created_sessions(client):
    """Per-test backstop: a mid-test assertion failure must not orphan the
    fake ACP subprocess on the shared app (#91)."""
    _CREATED_SESSIONS.clear()
    yield
    for workspace_id, session_id in _CREATED_SESSIONS:
        # Best-effort: the test's own failure is the signal that matters.
        with contextlib.suppress(Exception):
            client.delete(_session_url(workspace_id, session_id))
    _CREATED_SESSIONS.clear()


ECHO_SCRIPT = {
    "on_prompt": [
        {
            "notify": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "pong"},
            }
        }
    ],
}

HUMAN_PERMISSION_SCRIPT = {
    "on_prompt": [
        {
            "permission": {
                "toolCall": {"toolCallId": "tc-bash", "title": "Bash: ls"},
                "options": [
                    {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
                ],
            }
        }
    ],
}


def _wait_for(condition, timeout: float = 20.0, interval: float = 0.05) -> None:
    wait_for_predicate(condition, timeout=timeout, interval=interval)


def _register_fake_agent(
    client, tmp_path, script: dict | None = None, agent_id="fake-agent"
) -> Path:
    script_path = tmp_path / f"{agent_id}-script.json"
    script_path.write_text(json.dumps(script if script is not None else ECHO_SCRIPT))
    response = client.put(
        "/api/admin/studio-agents",
        json={
            "api_base": "http://127.0.0.1:8000",
            "agents": [
                {
                    "id": agent_id,
                    "label": "Fake Agent",
                    "command": sys.executable,
                    "args": [str(FAKE_AGENT), str(script_path)],
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    return script_path


_CREATE_COUNT = 0


def _create_workspace(client, name="Chat WS") -> str:
    # v62: id==key and unique per call within a test (TRUNCATE isolation
    # resets the counter each test).
    global _CREATE_COUNT
    _CREATE_COUNT += 1
    ws_id = (
        "education_video_problems_generation"
        if _CREATE_COUNT == 1
        else f"education_video_problems_generation_{_CREATE_COUNT}"
    )
    response = client.post(
        "/api/workspaces",
        json={"id": ws_id, "name": name},
    )
    assert response.status_code == 200, response.text
    return response.json()["workspace"]["id"]


@pytest.fixture(autouse=True)
def _reset_create_count():
    global _CREATE_COUNT
    _CREATE_COUNT = 0
    yield


def _create_session(client, workspace_id: str) -> str:
    response = client.post(
        f"/api/workspaces/{workspace_id}/studio-chat/sessions",
        json={"agent_id": "fake-agent", "title": "t"},
    )
    assert response.status_code == 200, response.text
    session_id = response.json()["session"]["id"]
    _CREATED_SESSIONS.append((workspace_id, session_id))
    return session_id


def _session_url(workspace_id: str, session_id: str) -> str:
    return f"/api/workspaces/{workspace_id}/studio-chat/sessions/{session_id}"


def _member_client(client, username="chat-member", password="pw1"):
    response = client.post("/api/users", json={"username": username, "password": password})
    assert response.status_code == 201, response.text
    member_id = response.json()["id"]
    member = client.__class__(client.app)
    response = member.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    member.headers["x-agent-legion-request"] = "1"
    return member, member_id


def test_anonymous_requests_return_401(anon_client) -> None:
    base = "/api/workspaces/ws-1/studio-chat"
    assert anon_client.get(f"{base}/agents").status_code == 401
    assert anon_client.get(f"{base}/sessions").status_code == 401
    assert anon_client.post(f"{base}/sessions", json={"agent_id": "x"}).status_code == 401
    assert anon_client.get(f"{base}/sessions/s-1").status_code == 401
    assert anon_client.get(f"{base}/sessions/s-1/messages").status_code == 401
    assert anon_client.post(f"{base}/sessions/s-1/messages", json={"text": "hi"}).status_code == 401
    assert anon_client.post(f"{base}/sessions/s-1/cancel").status_code == 401
    assert anon_client.delete(f"{base}/sessions/s-1").status_code == 401
    assert (
        anon_client.post(f"{base}/sessions/s-1/permissions/r-1", json={"deny": True}).status_code
        == 401
    )
    assert (
        anon_client.put(
            f"{base}/sessions/s-1/context", json={"selected_node_key": None}
        ).status_code
        == 401
    )


def test_non_member_gets_404(client, job_db, tmp_path) -> None:
    _register_fake_agent(client, tmp_path)
    workspace_id = _create_workspace(client)
    member, _ = _member_client(client)
    assert member.get(f"/api/workspaces/{workspace_id}/studio-chat/sessions").status_code == 404
    assert (
        member.post(
            f"/api/workspaces/{workspace_id}/studio-chat/sessions",
            json={"agent_id": "fake-agent"},
        ).status_code
        == 404
    )


def test_member_sessions_are_owner_scoped_and_viewer_read_only(client, job_db, tmp_path) -> None:
    _register_fake_agent(client, tmp_path)
    workspace_id = _create_workspace(client)
    session_id = _create_session(client, workspace_id)
    editor, editor_id = _member_client(client, username="chat-editor")
    viewer, viewer_id = _member_client(client, username="chat-viewer")
    job_db.upsert_workspace_member(workspace_id, editor_id, "editor")
    job_db.upsert_workspace_member(workspace_id, viewer_id, "viewer")
    base = f"/api/workspaces/{workspace_id}/studio-chat"
    try:
        for member in (editor, viewer):
            assert member.get(f"{base}/agents").status_code == 200
            response = member.get(f"{base}/sessions")
            assert response.status_code == 200
            assert response.json()["sessions"] == []
            assert member.get(f"{base}/sessions/{session_id}").status_code == 404
            assert member.get(f"{base}/sessions/{session_id}/messages").status_code == 404
        assert (
            editor.post(f"{base}/sessions/{session_id}/messages", json={"text": "hi"}).status_code
            == 404
        )
        assert editor.post(f"{base}/sessions/{session_id}/cancel").status_code == 404
        assert (
            editor.put(
                f"{base}/sessions/{session_id}/context", json={"selected_node_key": "n"}
            ).status_code
            == 404
        )
        assert (
            editor.post(
                f"{base}/sessions/{session_id}/permissions/allow-all", json={"enabled": True}
            ).status_code
            == 404
        )
        assert viewer.post(f"{base}/sessions", json={"agent_id": "fake-agent"}).status_code == 403
        assert (
            viewer.post(f"{base}/sessions/{session_id}/messages", json={"text": "hi"}).status_code
            == 403
        )
    finally:
        client.delete(_session_url(workspace_id, session_id))


def test_agents_endpoint_hides_command_lines(client, tmp_path) -> None:
    _register_fake_agent(client, tmp_path)
    workspace_id = _create_workspace(client)
    response = client.get(f"/api/workspaces/{workspace_id}/studio-chat/agents")
    assert response.status_code == 200
    agents = response.json()["agents"]
    assert agents == [{"id": "fake-agent", "label": "Fake Agent"}]
    assert sys.executable not in json.dumps(response.json())


def test_full_conversation_flow_and_token_hygiene(client, tmp_path) -> None:
    script_path = _register_fake_agent(client, tmp_path)
    workspace_id = _create_workspace(client)
    session_id = _create_session(client, workspace_id)
    url = _session_url(workspace_id, session_id)

    detail = client.get(url).json()["session"]
    assert detail["status"] == "idle"
    assert detail["title"] == "t"
    assert detail["acp_session_id"] == "fake-session-1"

    response = client.post(f"{url}/messages", json={"text": "ping"})
    assert response.status_code == 200, response.text
    assert response.json()["message"]["role"] == "user"

    def turn_finished() -> bool:
        messages = client.get(f"{url}/messages").json()["messages"]
        return any(m["kind"] == "text" and m["role"] == "agent" for m in messages)

    _wait_for(turn_finished)
    messages = client.get(f"{url}/messages").json()["messages"]
    agent_text = next(m for m in messages if m["kind"] == "text" and m["role"] == "agent")
    assert agent_text["content"]["text"] == "pong"
    # The turn never touched an agent-legion MCP tool: run flagged, not silent.
    assert client.get(url).json()["session"]["mcp_status"] == "unverified"

    # Token hygiene: the injected scoped token works against the tool surface
    # while the session lives, appears in no API payload, and dies on close.
    sink = [
        json.loads(line) for line in Path(str(script_path) + ".sink.jsonl").read_text().splitlines()
    ]
    new_session = next(
        e["received"] for e in sink if e.get("received", {}).get("method") == "session/new"
    )
    mcp_server = new_session["params"]["mcpServers"][0]
    headers = {item["name"]: item["value"] for item in mcp_server["headers"]}
    token = headers["Authorization"].removeprefix("Bearer ")
    assert mcp_server["url"] == "http://127.0.0.1:8000/api/studio-agent/mcp"
    tools = client.get(
        f"/api/studio-agent/tools/workspaces/{workspace_id}/workflow/active",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert tools.status_code == 200
    assert token not in json.dumps(client.get(f"{url}/messages").json())
    assert token not in json.dumps(client.get(url).json())

    closed = client.delete(url)
    assert closed.status_code == 200
    assert closed.json()["session"]["status"] == "closed"
    revoked = client.get(
        f"/api/studio-agent/tools/workspaces/{workspace_id}/workflow/active",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert revoked.status_code == 401


def test_permission_forward_and_answer_via_api(client, tmp_path) -> None:
    _register_fake_agent(client, tmp_path, script=HUMAN_PERMISSION_SCRIPT)
    workspace_id = _create_workspace(client)
    session_id = _create_session(client, workspace_id)
    url = _session_url(workspace_id, session_id)

    client.post(f"{url}/messages", json={"text": "run ls"})
    _wait_for(lambda: client.get(url).json()["session"]["status"] == "awaiting_permission")

    pending = next(
        m
        for m in client.get(f"{url}/messages").json()["messages"]
        if m["kind"] == "permission" and m["content"].get("status") == "pending"
    )
    request_id = pending["content"]["request_id"]
    assert pending["content"]["tool_call"]["title"] == "Bash: ls"
    assert [o["optionId"] for o in pending["content"]["options"]] == ["allow", "deny"]

    resolved = client.post(f"{url}/permissions/{request_id}", json={"option_id": "allow"})
    assert resolved.status_code == 200, resolved.text
    _wait_for(lambda: client.get(url).json()["session"]["status"] == "idle")
    decisions = [
        m["content"]["decision"]
        for m in client.get(f"{url}/messages").json()["messages"]
        if m["kind"] == "permission" and m["content"].get("status") == "resolved"
    ]
    assert decisions and decisions[-1].get("option_id") == "allow"
    client.delete(url)


def test_permission_answer_requires_option_or_deny(client, tmp_path) -> None:
    _register_fake_agent(client, tmp_path)
    workspace_id = _create_workspace(client)
    session_id = _create_session(client, workspace_id)
    url = _session_url(workspace_id, session_id)
    response = client.post(f"{url}/permissions/r-x", json={})
    assert response.status_code == 422
    response = client.post(f"{url}/permissions/r-x", json={"option_id": "allow"})
    assert response.status_code == 404
    client.delete(url)


def test_cross_workspace_session_is_not_found(client, tmp_path) -> None:
    _register_fake_agent(client, tmp_path)
    workspace_a = _create_workspace(client, "WS A")
    workspace_b = _create_workspace(client, "WS B")
    session_id = _create_session(client, workspace_a)
    try:
        assert client.get(_session_url(workspace_b, session_id)).status_code == 404
        assert (
            client.post(
                _session_url(workspace_b, session_id) + "/messages", json={"text": "hi"}
            ).status_code
            == 404
        )
    finally:
        client.delete(_session_url(workspace_a, session_id))


def test_context_update_route_roundtrip_and_scope_guard(client, tmp_path) -> None:
    """PUT context records the live Studio node selection; the session's own
    scoped token (the agent) must not rewrite the context it reads back."""
    script_path = _register_fake_agent(client, tmp_path)
    workspace_id = _create_workspace(client)
    session_id = _create_session(client, workspace_id)
    url = _session_url(workspace_id, session_id)
    try:
        response = client.put(f"{url}/context", json={"selected_node_key": "node-a"})
        assert response.status_code == 200, response.text
        assert response.json()["session"]["selected_node_key"] == "node-a"
        assert client.get(url).json()["session"]["selected_node_key"] == "node-a"
        cleared = client.put(f"{url}/context", json={"selected_node_key": None})
        assert cleared.status_code == 200
        assert cleared.json()["session"]["selected_node_key"] is None

        sink = [
            json.loads(line)
            for line in Path(str(script_path) + ".sink.jsonl").read_text().splitlines()
        ]
        new_session = next(
            e["received"] for e in sink if e.get("received", {}).get("method") == "session/new"
        )
        headers = {
            item["name"]: item["value"]
            for item in new_session["params"]["mcpServers"][0]["headers"]
        }
        scoped = client.put(
            f"{url}/context",
            json={"selected_node_key": "node-b"},
            headers={"Authorization": headers["Authorization"]},
        )
        assert scoped.status_code == 403
        assert client.get(url).json()["session"]["selected_node_key"] is None
    finally:
        client.delete(url)


def test_context_update_partial_fields(client, tmp_path) -> None:
    """PUT context is a partial update: a draft-only push keeps the pushed
    selected node, and a selection-only push keeps the pushed draft."""
    _register_fake_agent(client, tmp_path)
    workspace_id = _create_workspace(client)
    session_id = _create_session(client, workspace_id)
    url = _session_url(workspace_id, session_id)
    try:
        response = client.put(
            f"{url}/context", json={"selected_node_key": "node-a", "draft_yaml": "key: wf\n"}
        )
        assert response.status_code == 200, response.text
        assert response.json()["session"]["selected_node_key"] == "node-a"
        assert response.json()["session"]["draft_yaml"] == "key: wf\n"

        draft_only = client.put(f"{url}/context", json={"draft_yaml": "key: wf2\n"})
        assert draft_only.status_code == 200, draft_only.text
        assert draft_only.json()["session"]["selected_node_key"] == "node-a"
        assert draft_only.json()["session"]["draft_yaml"] == "key: wf2\n"

        selection_only = client.put(f"{url}/context", json={"selected_node_key": None})
        assert selection_only.status_code == 200, selection_only.text
        assert selection_only.json()["session"]["selected_node_key"] is None
        assert selection_only.json()["session"]["draft_yaml"] == "key: wf2\n"
        assert client.get(url).json()["session"]["draft_yaml"] == "key: wf2\n"
    finally:
        client.delete(url)


def test_create_session_with_unknown_agent_is_400(client, tmp_path) -> None:
    _register_fake_agent(client, tmp_path)
    workspace_id = _create_workspace(client)
    response = client.post(
        f"/api/workspaces/{workspace_id}/studio-chat/sessions", json={"agent_id": "nope"}
    )
    assert response.status_code == 400


def test_scoped_token_reads_are_bound_to_session_workspace(client, tmp_path) -> None:
    """#158: a workspace-bound run token may read its own workspace's chat
    data but gets 403 on any other workspace the initiating user can see."""
    script_path = _register_fake_agent(client, tmp_path)
    workspace_a = _create_workspace(client, "WS A")
    workspace_b = _create_workspace(client, "WS B")
    session_id = _create_session(client, workspace_a)
    url_a = _session_url(workspace_a, session_id)
    try:
        sink = [
            json.loads(line)
            for line in Path(str(script_path) + ".sink.jsonl").read_text().splitlines()
        ]
        new_session = next(
            e["received"] for e in sink if e.get("received", {}).get("method") == "session/new"
        )
        headers = {
            item["name"]: item["value"]
            for item in new_session["params"]["mcpServers"][0]["headers"]
        }
        scoped = {"Authorization": headers["Authorization"]}
        base_a = f"/api/workspaces/{workspace_a}/studio-chat"
        assert client.get(f"{base_a}/sessions", headers=scoped).status_code == 200
        assert client.get(url_a, headers=scoped).status_code == 200
        assert client.get(f"{url_a}/messages", headers=scoped).status_code == 200
        base_b = f"/api/workspaces/{workspace_b}/studio-chat"
        assert client.get(f"{base_b}/sessions", headers=scoped).status_code == 403
        assert client.get(_session_url(workspace_b, session_id), headers=scoped).status_code == 403
        assert (
            client.get(
                _session_url(workspace_b, session_id) + "/messages", headers=scoped
            ).status_code
            == 403
        )
    finally:
        client.delete(url_a)


def test_allow_all_route_registers_before_permission_answer() -> None:
    # FastAPI matches routes in registration order: the fixed
    # permissions/allow-all path (studio_chat_config sub-router, #368) must
    # register before guarded's permissions/{request_id} template, or the
    # allow-all toggle would be swallowed as request_id="allow-all".
    from typing import Any, cast

    from server.app.routes.studio_chat import create_studio_chat_router

    router = create_studio_chat_router(cast("Any", None))
    paths = [getattr(route, "path", "") for route in router.routes]
    allow_all = next(i for i, p in enumerate(paths) if p.endswith("/permissions/allow-all"))
    answer = next(i for i, p in enumerate(paths) if p.endswith("/permissions/{request_id}"))
    assert allow_all < answer


def _seed_chat_history(client, job_db, message_count: int) -> tuple[str, str]:
    """Direct-DB session + message rows: paging tests assert on stored rows,
    not on agent turns, so no fake ACP subprocess is spawned."""
    workspace_id = _create_workspace(client)
    user_id = str(job_db.create_user("chat-history-user", password_hash=None)["id"])
    session_id = job_db.create_studio_chat_session(workspace_id, user_id, "test-agent")
    for i in range(message_count):
        job_db.append_studio_chat_message(session_id, "text", "user", {"text": f"m{i}"})
    return workspace_id, session_id


def _get_messages(client, workspace_id: str, session_id: str, **params) -> dict:
    response = client.get(f"{_session_url(workspace_id, session_id)}/messages", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_messages_default_page_is_latest_window_with_has_more(client, job_db) -> None:
    # #411 regression + #1120 PR-3: the default/after_seq path keeps the
    # 500-row window (no behavior change until the frontend pages up), and
    # has_more tells the panel an earlier page exists.
    workspace_id, session_id = _seed_chat_history(client, job_db, 600)
    all_seqs = [m["seq"] for m in job_db.list_studio_chat_messages(session_id)]

    payload = _get_messages(client, workspace_id, session_id)
    seqs = [m["seq"] for m in payload["messages"]]
    assert seqs == all_seqs[-500:]
    assert payload["has_more"] is True


def test_messages_before_seq_pages_upward_without_gaps(client, job_db) -> None:
    # Page-up pages are 100 rows (user-initiated wait, payload control).
    workspace_id, session_id = _seed_chat_history(client, job_db, 250)
    all_seqs = [m["seq"] for m in job_db.list_studio_chat_messages(session_id)]

    page1 = _get_messages(client, workspace_id, session_id, before_seq=all_seqs[-1] + 1)
    page2 = _get_messages(client, workspace_id, session_id, before_seq=page1["messages"][0]["seq"])
    page3 = _get_messages(client, workspace_id, session_id, before_seq=page2["messages"][0]["seq"])

    assert page1["has_more"] is True
    assert page2["has_more"] is True
    assert page3["has_more"] is False
    seqs1 = [m["seq"] for m in page1["messages"]]
    seqs2 = [m["seq"] for m in page2["messages"]]
    seqs3 = [m["seq"] for m in page3["messages"]]
    assert seqs1 == all_seqs[150:]
    assert seqs2 == all_seqs[50:150]
    assert seqs3 == all_seqs[:50]
    # Seamless tiling: consecutive pages neither overlap nor leave a gap.
    assert seqs3 + seqs2 + seqs1 == all_seqs


def test_messages_before_seq_exact_page_boundary(client, job_db) -> None:
    # The PR-4 flow: page up from the default 500-row window; the older side
    # holding exactly one full page must not report has_more.
    workspace_id, session_id = _seed_chat_history(client, job_db, 600)
    all_seqs = [m["seq"] for m in job_db.list_studio_chat_messages(session_id, limit=1000)]

    page0 = _get_messages(client, workspace_id, session_id)
    assert [m["seq"] for m in page0["messages"]] == all_seqs[100:]
    page1 = _get_messages(client, workspace_id, session_id, before_seq=page0["messages"][0]["seq"])
    assert [m["seq"] for m in page1["messages"]] == all_seqs[:100]
    assert page1["has_more"] is False


def test_messages_before_seq_empty_page_has_more_false(client, job_db) -> None:
    # 0 rows must stay distinguishable from "no earlier history": both are
    # messages=[], and has_more=false is what stops the panel from refetching.
    workspace_id, session_id = _seed_chat_history(client, job_db, 5)
    first = _get_messages(client, workspace_id, session_id)["messages"][0]
    payload = _get_messages(client, workspace_id, session_id, before_seq=first["seq"])
    assert payload["messages"] == []
    assert payload["has_more"] is False


def test_messages_after_seq_and_before_seq_are_mutually_exclusive(client, job_db) -> None:
    workspace_id, session_id = _seed_chat_history(client, job_db, 3)
    response = client.get(
        f"{_session_url(workspace_id, session_id)}/messages",
        params={"after_seq": 1, "before_seq": 3},
    )
    assert response.status_code == 422


def test_messages_cursor_validation(client, job_db) -> None:
    workspace_id, session_id = _seed_chat_history(client, job_db, 3)
    url = f"{_session_url(workspace_id, session_id)}/messages"
    assert client.get(url, params={"before_seq": 0}).status_code == 422
    assert client.get(url, params={"before_seq": -1}).status_code == 422
    assert client.get(url, params={"before_seq": "abc"}).status_code == 422
    assert client.get(url, params={"after_seq": -1}).status_code == 422


def test_messages_default_response_unchanged_for_short_history(client, job_db) -> None:
    # Regression: without before_seq the endpoint behaves exactly as before
    # (ascending full history, after_seq refill), now with has_more=false.
    workspace_id, session_id = _seed_chat_history(client, job_db, 3)
    payload = _get_messages(client, workspace_id, session_id)
    assert [m["content"]["text"] for m in payload["messages"]] == ["m0", "m1", "m2"]
    assert payload["has_more"] is False

    refill = _get_messages(
        client, workspace_id, session_id, after_seq=payload["messages"][1]["seq"]
    )
    assert [m["content"]["text"] for m in refill["messages"]] == ["m2"]
    assert refill["has_more"] is False


# -- single-message point read (#1236) --------------------------------------


def test_get_message_by_id(client, job_db) -> None:
    workspace_id, session_id = _seed_chat_history(client, job_db, 3)
    target = job_db.list_studio_chat_messages(session_id)[1]

    response = client.get(f"{_session_url(workspace_id, session_id)}/messages/{target['id']}")

    assert response.status_code == 200, response.text
    message = response.json()["message"]
    assert message["id"] == target["id"]
    assert message["seq"] == target["seq"]
    assert message["content"] == {"text": "m1"}


def test_get_message_by_id_unknown_and_cross_session_are_404(client, job_db) -> None:
    workspace_id, session_id = _seed_chat_history(client, job_db, 2)
    other_user = str(job_db.create_user("chat-history-user-2", password_hash=None)["id"])
    other_session = job_db.create_studio_chat_session(workspace_id, other_user, "test-agent")
    job_db.append_studio_chat_message(other_session, "text", "user", {"text": "other"})
    foreign = job_db.list_studio_chat_messages(other_session)[0]
    url = f"{_session_url(workspace_id, session_id)}/messages"
    assert client.get(f"{url}/no-such-id").status_code == 404
    # 跨会话 id 同样 404：不可探测其他会话的消息 id。
    assert client.get(f"{url}/{foreign['id']}").status_code == 404


def test_get_message_by_id_wrong_workspace_is_404(client, job_db) -> None:
    workspace_id, session_id = _seed_chat_history(client, job_db, 1)
    row = job_db.list_studio_chat_messages(session_id)[0]
    other_workspace = _create_workspace(client)
    response = client.get(
        f"/api/workspaces/{other_workspace}/studio-chat/sessions/{session_id}/messages/{row['id']}"
    )
    assert response.status_code == 404


def test_get_message_by_id_requires_auth(anon_client) -> None:
    response = anon_client.get("/api/workspaces/ws/studio-chat/sessions/s-1/messages/m-1")
    assert response.status_code == 401


def test_member_allow_all_and_permission_approval_fail_closed(client, job_db, tmp_path) -> None:
    _register_fake_agent(client, tmp_path, HUMAN_PERMISSION_SCRIPT)
    workspace_id = _create_workspace(client)
    editor, editor_id = _member_client(client, username="chat-demoted-editor")
    job_db.upsert_workspace_member(workspace_id, editor_id, "editor")
    session_id = _create_session(editor, workspace_id)
    job_db.update_studio_chat_session(session_id, allow_all_permissions=True)
    url = _session_url(workspace_id, session_id)

    response = editor.post(f"{url}/messages", json={"text": "run local command"})
    assert response.status_code == 200, response.text

    def permission_pending() -> bool:
        messages = editor.get(f"{url}/messages").json()["messages"]
        return any(
            message["kind"] == "permission" and message["content"].get("status") == "pending"
            for message in messages
        )

    _wait_for(permission_pending)
    pending = next(
        message
        for message in editor.get(f"{url}/messages").json()["messages"]
        if message["kind"] == "permission" and message["content"].get("status") == "pending"
    )
    request_id = pending["content"]["request_id"]
    assert (
        editor.post(f"{url}/permissions/{request_id}", json={"option_id": "allow"}).status_code
        == 403
    )
    assert editor.post(f"{url}/permissions/allow-all", json={"enabled": True}).status_code == 403
    assert editor.put(f"{url}/context", json={"draft_yaml": "key: x"}).status_code == 403
    assert editor.post(f"{url}/permissions/{request_id}", json={"deny": True}).status_code == 200
