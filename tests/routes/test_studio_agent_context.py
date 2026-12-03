"""Session context endpoint for the get_studio_context MCP tool (schema v45).

``GET /api/studio-agent/tools/chat-sessions/{session_id}/context`` returns the
session's bound workspace, the human's live Studio node selection, and the
active workflow's structural summary. Bound and unbound tokens both require
current admin/membership; a workspace-bound run token may only read sessions
of its own workspace. Mismatches are 404 so session ids of other workspaces
cannot be probed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from server.app.auth import scoped_tokens

FAKE_AGENT = Path(__file__).resolve().parents[1] / "helpers" / "fake_acp_agent.py"


def _register_fake_agent(client, tmp_path) -> Path:
    script_path = tmp_path / "fake-agent-script.json"
    script_path.write_text(json.dumps({"on_prompt": []}), encoding="utf-8")
    response = client.put(
        "/api/admin/studio-agents",
        json={
            "api_base": "http://127.0.0.1:8000",
            "agents": [
                {
                    "id": "fake-agent",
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


def _create_workspace(client, name: str = "Context WS") -> str:
    # v62: id==key, unique per call within a test (TRUNCATE isolation resets
    # the counter each test).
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
    # v62: creation seeds nothing; publish the demo revision so chat context
    # resolution (active revision) sees the DAG.
    from tests.helpers import publish_builtin_revision

    publish_builtin_revision(client.app.state.job_db, ws_id)
    return str(response.json()["workspace"]["id"])


@pytest.fixture(autouse=True)
def _reset_create_count():
    global _CREATE_COUNT
    _CREATE_COUNT = 0
    yield


def _create_session(client, workspace_id: str) -> str:
    response = client.post(
        f"/api/workspaces/{workspace_id}/studio-chat/sessions",
        json={"agent_id": "fake-agent", "title": ""},
    )
    assert response.status_code == 200, response.text
    return str(response.json()["session"]["id"])


def _session_token(script_path: Path) -> str:
    sink = [
        json.loads(line) for line in Path(str(script_path) + ".sink.jsonl").read_text().splitlines()
    ]
    new_session = next(
        e["received"] for e in sink if e.get("received", {}).get("method") == "session/new"
    )
    headers = {
        item["name"]: item["value"] for item in new_session["params"]["mcpServers"][0]["headers"]
    }
    return headers["Authorization"].removeprefix("Bearer ")


def _context_url(session_id: str) -> str:
    return f"/api/studio-agent/tools/chat-sessions/{session_id}/context"


def test_bound_token_reads_own_session_context(client, job_db, tmp_path) -> None:
    script_path = _register_fake_agent(client, tmp_path)
    workspace_id = _create_workspace(client)
    session_id = _create_session(client, workspace_id)
    token = _session_token(script_path)
    try:
        selected = client.put(
            f"/api/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/context",
            json={"selected_node_key": "parse_question"},
        )
        assert selected.status_code == 200, selected.text

        response = client.get(
            _context_url(session_id), headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 200, response.text
        context = response.json()
        assert context["workspace_id"] == workspace_id
        assert context["selected_node_key"] == "parse_question"
        workflow = context["workflow"]
        assert workflow["workflow_key"] == "education_video_problems_generation"
        assert workflow["version"] >= 1
        assert workflow["nodes"] and {node["capability"] for node in workflow["nodes"]}
        assert all(set(node) == {"key", "capability"} for node in workflow["nodes"])
        # The synthetic start node carries no capability: the chat agent only
        # sees executable nodes.
        assert "_start" not in {node["key"] for node in workflow["nodes"]}
    finally:
        client.delete(f"/api/workspaces/{workspace_id}/studio-chat/sessions/{session_id}")


def test_context_carries_canvas_draft_mirror(client, job_db, tmp_path) -> None:
    """The payload's draft_yaml is null until the human's Studio pushes the
    canvas' unpublished draft through the PUT context route. #1226 八轮复审
    P1：会话行推送的 draft_yaml 与代次分属两条写入/读取通道——另读当前
    代次配给旧 YAML 会让 agent 拿错配 base 静默覆盖未见草稿；因此上下文
    不再携带 draft_generation，CAS base 一律从 get_workflow_draft 的原子
    状态读取。"""
    script_path = _register_fake_agent(client, tmp_path)
    workspace_id = _create_workspace(client)
    session_id = _create_session(client, workspace_id)
    token = _session_token(script_path)
    try:
        response = client.get(
            _context_url(session_id), headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 200, response.text
        assert response.json()["draft_yaml"] is None
        assert "draft_generation" not in response.json()

        pushed = client.put(
            f"/api/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/context",
            json={"draft_yaml": "key: wf\nnodes: {}\n"},
        )
        assert pushed.status_code == 200, pushed.text
        # The canvas draft store row advancing must NOT leak a mismatched
        # generation into the session mirror.
        saved = client.put(
            f"/api/workspaces/{workspace_id}/workflow-draft",
            json={"definition_yaml": "key: wf\nschema_version: 2\nnodes: {}\nedges: []\n"},
        )
        assert saved.status_code == 200, saved.text
        response = client.get(
            _context_url(session_id), headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 200, response.text
        assert response.json()["draft_yaml"] == "key: wf\nnodes: {}\n"
        assert "draft_generation" not in response.json()
    finally:
        client.delete(f"/api/workspaces/{workspace_id}/studio-chat/sessions/{session_id}")


def test_bound_token_gets_404_on_foreign_workspace_session(client, job_db, tmp_path) -> None:
    script_path = _register_fake_agent(client, tmp_path)
    workspace_a = _create_workspace(client, "Context WS A")
    workspace_b = _create_workspace(client, "Context WS B")
    session_a = _create_session(client, workspace_a)
    session_b = _create_session(client, workspace_b)
    token_a = _session_token(script_path)
    try:
        foreign = client.get(
            _context_url(session_b), headers={"Authorization": f"Bearer {token_a}"}
        )
        unknown = client.get(
            _context_url("no-such-session"), headers={"Authorization": f"Bearer {token_a}"}
        )
        assert foreign.status_code == unknown.status_code == 404
        assert foreign.json() == unknown.json() == {"detail": "Chat session not found"}
        own = client.get(_context_url(session_a), headers={"Authorization": f"Bearer {token_a}"})
        assert own.status_code == 200, own.text
        assert own.json()["workspace_id"] == workspace_a
    finally:
        client.delete(f"/api/workspaces/{workspace_a}/studio-chat/sessions/{session_a}")
        client.delete(f"/api/workspaces/{workspace_b}/studio-chat/sessions/{session_b}")


def test_unbound_self_service_token_keeps_legacy_behaviour(client, job_db, tmp_path) -> None:
    """Tokens minted via /api/studio-agent-tokens carry no workspace binding;
    held by an admin they read any session's context (membership rule for
    non-admin holders is covered by the next test)."""
    _register_fake_agent(client, tmp_path)
    workspace_id = _create_workspace(client)
    session_id = _create_session(client, workspace_id)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    token = scoped_tokens.mint_scoped_token(job_db, admin_id, origin="user")
    try:
        response = client.get(
            _context_url(session_id), headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 200, response.text
        assert response.json()["workspace_id"] == workspace_id
        assert response.json()["selected_node_key"] is None
    finally:
        client.delete(f"/api/workspaces/{workspace_id}/studio-chat/sessions/{session_id}")


def test_unbound_token_requires_membership_and_session_ownership(client, job_db, tmp_path) -> None:
    _register_fake_agent(client, tmp_path)
    workspace_id = _create_workspace(client)
    session_id = _create_session(client, workspace_id)
    outsider_id = str(job_db.create_user("ctx-outsider", password_hash=None)["id"])
    outsider = client.__class__(client.app)
    outsider.headers["authorization"] = (
        f"Bearer {scoped_tokens.mint_scoped_token(job_db, outsider_id, origin='user')}"
    )
    try:
        non_member = outsider.get(_context_url(session_id))
        assert non_member.status_code == 404
        job_db.upsert_workspace_member(workspace_id, outsider_id, "viewer")
        non_owner = outsider.get(_context_url(session_id))
        unknown = outsider.get(_context_url("no-such-session"))
        assert non_owner.status_code == unknown.status_code == 404
        assert non_owner.json() == unknown.json() == {"detail": "Chat session not found"}

        own_session = job_db.create_studio_chat_session(workspace_id, outsider_id, "agent-x")
        response = outsider.get(_context_url(own_session))
        assert response.status_code == 200, response.text
        assert response.json()["workspace_id"] == workspace_id
    finally:
        client.delete(f"/api/workspaces/{workspace_id}/studio-chat/sessions/{session_id}")


def test_unknown_session_is_404_and_full_session_is_403(client, job_db, tmp_path) -> None:
    del tmp_path
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    token = scoped_tokens.mint_scoped_token(job_db, admin_id, origin="user")
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    assert scoped.get(_context_url("no-such-session")).status_code == 404
    # Full user sessions never reach the tool surface; anonymous gets 401.
    assert client.get(_context_url("no-such-session")).status_code == 403
    anon = client.__class__(client.app)
    assert anon.get(_context_url("no-such-session")).status_code == 401


def _member_scoped_client(client, job_db, workspace_id: str, *, bound: bool):
    user_id = str(job_db.create_user("ctx-revoked-member", password_hash=None)["id"])
    job_db.upsert_workspace_member(workspace_id, user_id, "editor")
    token = scoped_tokens.mint_scoped_token(
        job_db,
        user_id,
        origin="run" if bound else "user",
        workspace_id=workspace_id if bound else None,
    )
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    return scoped, user_id


@pytest.mark.parametrize("bound", [True, False], ids=["bound", "unbound"])
def test_context_member_removal_revokes_draft_access_immediately(
    client, job_db, bound: bool
) -> None:
    workspace_id = _create_workspace(client)
    scoped, user_id = _member_scoped_client(client, job_db, workspace_id, bound=bound)
    session_id = job_db.create_studio_chat_session(workspace_id, user_id, "agent-x")
    job_db.update_studio_chat_session(
        session_id,
        selected_node_key="parse_question",
        draft_yaml="private: draft-material\n",
    )

    allowed = scoped.get(_context_url(session_id))
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["draft_yaml"] == "private: draft-material\n"

    job_db.upsert_workspace_member(workspace_id, user_id, "viewer")
    assert scoped.get(_context_url(session_id)).status_code == 200

    job_db.delete_workspace_member(workspace_id, user_id)
    revoked = scoped.get(_context_url(session_id))
    unknown = scoped.get(_context_url("no-such-session"))
    assert revoked.status_code == unknown.status_code == 404
    assert revoked.json() == unknown.json() == {"detail": "Chat session not found"}
    assert "draft-material" not in revoked.text


def test_bound_admin_token_follows_demotion_and_current_membership(client, job_db) -> None:
    workspace_id = _create_workspace(client)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    token = scoped_tokens.mint_scoped_token(job_db, admin_id, workspace_id=workspace_id)
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    session_id = job_db.create_studio_chat_session(workspace_id, admin_id, "agent-x")
    job_db.update_studio_chat_session(session_id, draft_yaml="private: admin-draft\n")
    assert scoped.get(_context_url(session_id)).status_code == 200

    job_db.update_user(admin_id, role="member")
    demoted = scoped.get(_context_url(session_id))
    unknown = scoped.get(_context_url("no-such-session"))
    assert demoted.status_code == unknown.status_code == 404
    assert demoted.json() == unknown.json() == {"detail": "Chat session not found"}
    assert "admin-draft" not in demoted.text

    job_db.upsert_workspace_member(workspace_id, admin_id, "viewer")
    restored = scoped.get(_context_url(session_id))
    assert restored.status_code == 200, restored.text
    assert restored.json()["draft_yaml"] == "private: admin-draft\n"


@pytest.mark.parametrize("bound", [True, False], ids=["bound", "unbound"])
def test_context_non_owner_and_unknown_sessions_share_404(client, job_db, bound: bool) -> None:
    workspace_id = _create_workspace(client)
    scoped, _attacker_id = _member_scoped_client(client, job_db, workspace_id, bound=bound)
    victim_id = str(job_db.create_user("ctx-victim", password_hash=None)["id"])
    victim_session = job_db.create_studio_chat_session(workspace_id, victim_id, "agent-x")
    job_db.update_studio_chat_session(victim_session, draft_yaml="private: victim-draft\n")

    response = scoped.get(_context_url(victim_session))
    unknown = scoped.get(_context_url("no-such-session"))
    assert response.status_code == unknown.status_code == 404
    assert response.json() == unknown.json() == {"detail": "Chat session not found"}
    assert "victim-draft" not in response.text

    admin_id = str(job_db.get_user_credentials("admin")["id"])
    admin_token = scoped_tokens.mint_scoped_token(job_db, admin_id, origin="user")
    admin = client.__class__(client.app)
    admin.headers["authorization"] = f"Bearer {admin_token}"
    allowed = admin.get(_context_url(victim_session))
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["draft_yaml"] == "private: victim-draft\n"
