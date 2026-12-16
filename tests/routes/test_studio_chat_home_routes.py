"""Full-session Home-switch API, live roles and immutable target requests."""

from __future__ import annotations

import pytest
from fastapi.responses import StreamingResponse

from server.app.auth.scoped_tokens import mint_scoped_token
from server.app.auth.sessions import hash_token
from tests.helpers import studio_chat_session_routes as helpers


@pytest.fixture(autouse=True)
def _cleanup(client):
    yield
    helpers.close_created_sessions(client)


def _workspace(client, workspace_id: str, name: str) -> None:
    response = client.post("/api/workspaces", json={"id": workspace_id, "name": name})
    assert response.status_code == 200, response.text


def _switch(client, workspace_id: str, session_id: str, target: str, generation: int, intent: str):
    return client.post(
        f"{helpers.url(workspace_id, session_id)}/home",
        json={
            "target_workspace_id": target,
            "expected_generation": generation,
            "intent_id": intent,
        },
    )


def _assert_session_reads(client, url: str, message_id: str, headers, status: int) -> None:
    for suffix in ("", "/messages", f"/messages/{message_id}"):
        response = client.get(url + suffix, headers=headers)
        assert response.status_code == status, response.text
    with client.stream("GET", f"{url}/events", headers=headers) as response:
        assert response.status_code == status


def _wait_idle(client, workspace_id: str, session_id: str) -> None:
    from tests.helpers import wait_for_predicate

    wait_for_predicate(
        lambda: (
            client.get(helpers.url(workspace_id, session_id)).json()["session"]["status"] == "idle"
        ),
        timeout=20,
        interval=0.05,
    )


def test_home_switch_round_trip_roles_replay_and_target_binding(client, job_db, tmp_path) -> None:
    script_path = helpers.register_fake_agent(client, tmp_path)
    for workspace_id, name in (("home_a", "Home A"), ("home_b", "Home B"), ("home_c", "Home C")):
        _workspace(client, workspace_id, name)
    editor, editor_id = helpers.member_client(client, "home-switch-editor")
    for workspace_id in ("home_a", "home_b"):
        job_db.upsert_workspace_member(workspace_id, editor_id, "editor")
    job_db.upsert_workspace_member("home_c", editor_id, "viewer")
    session_id = helpers.create_session(editor, "home_a", "保留这段历史")
    sent = editor.post(
        f"{helpers.url('home_a', session_id)}/messages", json={"text": "remember me"}
    )
    assert sent.status_code == 200, sent.text
    _wait_idle(editor, "home_a", session_id)
    old_headers = helpers.scoped_headers(script_path)
    old_token = old_headers["Authorization"].removeprefix("Bearer ")
    pending = editor.post(
        "/api/studio-agent/tools/target-workspaces/home_b/action-requests",
        headers=old_headers,
        json={
            "action": {
                "kind": "run_create",
                "items": [{"type": "text", "filename": "one.txt", "content": "one"}],
            },
            "idempotency_key": "home-switch-fixed-target",
        },
    )
    assert pending.status_code == 200, pending.text
    request_id = pending.json()["request"]["id"]

    switched = _switch(editor, "home_a", session_id, "home_b", 1, "intent-a-b")
    assert switched.status_code == 200, switched.text
    assert switched.json()["session"]["workspace_id"] == "home_a"
    assert switched.json()["session"]["home_workspace_id"] == "home_b"
    assert switched.json()["session"]["home_generation"] == 2
    replay = _switch(editor, "home_a", session_id, "home_b", 1, "intent-a-b")
    assert replay.status_code == 200
    assert replay.json()["session"]["home_generation"] == 2
    assert _switch(editor, "home_a", session_id, "home_a", 1, "intent-a-b").status_code == 409
    assert _switch(editor, "home_a", session_id, "home_b", 1, "stale-new-intent").status_code == 409
    assert _switch(editor, "home_a", session_id, "home_c", 2, "viewer-target").status_code == 403
    assert _switch(editor, "home_a", session_id, "missing", 2, "unknown-target").status_code == 404

    discovery = editor.get(
        "/api/workspaces/home_a/studio-chat/accessible-workspaces",
        params={"session_id": session_id},
    )
    assert discovery.status_code == 200, discovery.text
    assert discovery.json()["home_workspace_id"] == "home_b"
    history = editor.get(f"{helpers.url('home_a', session_id)}/messages")
    assert history.status_code == 200
    assert any(
        row["kind"] == "text" and row["content"].get("text") == "remember me"
        for row in history.json()["messages"]
    )
    request_path = f"/api/workspaces/home_a/studio-chat/action-requests/{request_id}"
    fixed_target = editor.get(request_path)
    assert fixed_target.status_code == 200
    assert fixed_target.json()["request"]["target_workspace_id"] == "home_b"
    assert job_db.get_scoped_token_user(hash_token(old_token)) is None
    unrelated = editor.get(
        "/api/workspaces/home_a/studio-chat/target-workspaces/home_c/workflow/active"
    )
    assert unrelated.status_code == 200, unrelated.text

    job_db.upsert_workspace_member("home_b", editor_id, "viewer")
    current_request = editor.get(request_path).json()["request"]
    denied = editor.post(
        f"/api/studio-agent/action-requests/{request_id}/confirm",
        json={
            "expected_payload_hash": current_request["payload_hash"],
            "expected_version": current_request["version"],
            "confirmation_key": "home-switch-viewer-confirm",
        },
    )
    assert denied.status_code == 403
    assert (
        editor.post(
            f"{helpers.url('home_a', session_id)}/messages", json={"text": "must not send"}
        ).status_code
        == 403
    )
    job_db.delete_workspace_member("home_b", editor_id)
    assert editor.get(request_path).status_code == 404
    assert (
        editor.get(
            "/api/workspaces/home_a/studio-chat/target-workspaces/home_c/workflow/active"
        ).status_code
        == 200
    )
    assert (
        editor.post(
            f"{helpers.url('home_a', session_id)}/messages", json={"text": "still refused"}
        ).status_code
        == 404
    )

    restored = _switch(editor, "home_a", session_id, "home_a", 2, "intent-b-a")
    assert restored.status_code == 200, restored.text
    assert restored.json()["session"]["home_workspace_id"] == "home_a"
    assert restored.json()["session"]["home_generation"] == 3
    old_replay = _switch(editor, "home_a", session_id, "home_b", 1, "intent-a-b")
    assert old_replay.status_code == 200
    assert old_replay.json()["session"]["home_workspace_id"] == "home_a"
    assert old_replay.json()["session"]["home_generation"] == 3
    resumed_send = editor.post(
        f"{helpers.url('home_a', session_id)}/messages", json={"text": "back in A"}
    )
    assert resumed_send.status_code == 200, resumed_send.text
    _wait_idle(editor, "home_a", session_id)


def test_home_switch_rejects_scoped_non_owner_and_anonymous(client, job_db, tmp_path) -> None:
    script_path = helpers.register_fake_agent(client, tmp_path)
    _workspace(client, "home_a", "Home A")
    _workspace(client, "home_b", "Home B")
    editor, editor_id = helpers.member_client(client, "home-owner")
    outsider, outsider_id = helpers.member_client(client, "home-outsider")
    for workspace_id in ("home_a", "home_b"):
        job_db.upsert_workspace_member(workspace_id, editor_id, "editor")
        job_db.upsert_workspace_member(workspace_id, outsider_id, "editor")
    session_id = helpers.create_session(editor, "home_a")
    scoped = helpers.scoped_headers(script_path)

    assert _switch(outsider, "home_a", session_id, "home_b", 1, "outsider").status_code == 404
    scoped_response = editor.post(
        f"{helpers.url('home_a', session_id)}/home",
        headers=scoped,
        json={
            "target_workspace_id": "home_b",
            "expected_generation": 1,
            "intent_id": "scoped",
        },
    )
    assert scoped_response.status_code == 403
    anonymous = client.__class__(client.app)
    assert _switch(anonymous, "home_a", session_id, "home_b", 1, "anonymous").status_code == 401
    assert _switch(editor, "home_a", session_id, "home_b", 1, "editor").status_code == 200


def test_expired_terminal_requests_and_closed_session_stay_closed(client, job_db, tmp_path) -> None:
    script_path = helpers.register_fake_agent(client, tmp_path)
    _workspace(client, "home_a", "Home A")
    _workspace(client, "home_b", "Home B")
    editor, editor_id = helpers.member_client(client, "home-terminal-editor")
    job_db.upsert_workspace_member("home_a", editor_id, "editor")
    job_db.upsert_workspace_member("home_b", editor_id, "editor")
    session_id = helpers.create_session(editor, "home_a")
    scoped = helpers.scoped_headers(script_path)
    requests = []
    for key in ("expired", "cancelled"):
        created = editor.post(
            "/api/studio-agent/tools/target-workspaces/home_b/action-requests",
            headers=scoped,
            json={
                "action": {
                    "kind": "run_create",
                    "items": [{"type": "text", "filename": f"{key}.txt", "content": key}],
                },
                "idempotency_key": f"home-terminal-{key}",
            },
        )
        assert created.status_code == 200, created.text
        requests.append(created.json()["request"])
    switched = _switch(editor, "home_a", session_id, "home_b", 1, "terminal-a-b")
    assert switched.status_code == 200, switched.text

    expired = requests[0]
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests set status='expired' where id=%s",
            (expired["id"],),
        )
    cancelled = requests[1]
    cancel = editor.post(
        f"/api/studio-agent/action-requests/{cancelled['id']}/cancel",
        json={
            "expected_payload_hash": cancelled["payload_hash"],
            "expected_version": cancelled["version"],
        },
    )
    assert cancel.status_code == 200, cancel.text
    for request in requests:
        current = editor.get(
            f"/api/workspaces/home_a/studio-chat/action-requests/{request['id']}"
        ).json()["request"]
        assert current["target_workspace_id"] == "home_b"
        assert current["status"] in {"expired", "cancelled"}
        confirm = editor.post(
            f"/api/studio-agent/action-requests/{request['id']}/confirm",
            json={
                "expected_payload_hash": current["payload_hash"],
                "expected_version": current["version"],
                "confirmation_key": f"terminal-{current['status']}",
            },
        )
        assert confirm.status_code == 409, confirm.text

    restored = _switch(editor, "home_a", session_id, "home_a", 2, "terminal-b-a")
    assert restored.status_code == 200, restored.text
    assert restored.json()["session"]["home_generation"] == 3
    assert editor.delete(helpers.url("home_a", session_id)).status_code == 200
    closed = _switch(editor, "home_a", session_id, "home_b", 3, "closed-switch")
    assert closed.status_code == 409, closed.text
    current = editor.get(helpers.url("home_a", session_id)).json()["session"]
    assert current["status"] == "closed"
    assert current["home_workspace_id"] == "home_a"
    assert current["home_generation"] == 3


def test_current_home_token_reads_origin_session_surface_across_switch_back(
    client, job_db, tmp_path, monkeypatch
) -> None:
    async def empty_event_stream(_request, _channel):
        return StreamingResponse(iter(()), media_type="text/event-stream")

    monkeypatch.setattr(client.app.state.job_event_manager, "connect", empty_event_stream)
    script_path = helpers.register_fake_agent(client, tmp_path)
    _workspace(client, "home_a", "Home A")
    _workspace(client, "home_b", "Home B")
    owner, owner_id = helpers.member_client(client, "home-read-owner")
    outsider, outsider_id = helpers.member_client(client, "home-read-outsider")
    for workspace_id in ("home_a", "home_b"):
        job_db.upsert_workspace_member(workspace_id, owner_id, "editor")
        job_db.upsert_workspace_member(workspace_id, outsider_id, "editor")
    session_id = helpers.create_session(owner, "home_a")
    sent = owner.post(
        f"{helpers.url('home_a', session_id)}/messages", json={"text": "stable history"}
    )
    assert sent.status_code == 200
    message_id = sent.json()["message"]["id"]
    _wait_idle(owner, "home_a", session_id)
    origin_url = helpers.url("home_a", session_id)
    old_token_headers = helpers.scoped_headers(script_path)

    assert _switch(owner, "home_a", session_id, "home_b", 1, "read-a-b").status_code == 200
    home_b_headers = helpers.scoped_headers(script_path)
    _assert_session_reads(owner, origin_url, message_id, old_token_headers, 401)
    _assert_session_reads(owner, origin_url, message_id, home_b_headers, 200)
    _assert_session_reads(owner, helpers.url("home_b", session_id), message_id, home_b_headers, 404)

    outsider_token = mint_scoped_token(job_db, outsider_id, origin="run", workspace_id="home_b")
    outsider_headers = {"Authorization": f"Bearer {outsider_token}"}
    _assert_session_reads(outsider, origin_url, message_id, outsider_headers, 404)

    assert (
        owner.get("/api/workspaces/home_a/studio-chat/sessions", headers=home_b_headers).status_code
        == 403
    )
    assert (
        owner.get("/api/workspaces/home_a/studio-chat/agents", headers=home_b_headers).status_code
        == 403
    )
    target_list = owner.get("/api/workspaces/home_b/studio-chat/sessions", headers=home_b_headers)
    assert target_list.status_code == 200
    assert target_list.json()["sessions"] == []

    job_db.delete_workspace_member("home_b", owner_id)
    _assert_session_reads(owner, origin_url, message_id, home_b_headers, 404)
    job_db.upsert_workspace_member("home_b", owner_id, "editor")

    assert _switch(owner, "home_a", session_id, "home_a", 2, "read-b-a").status_code == 200
    restored_headers = helpers.scoped_headers(script_path)
    _assert_session_reads(owner, origin_url, message_id, restored_headers, 200)
    _assert_session_reads(owner, origin_url, message_id, home_b_headers, 401)

    job_db.delete_workspace_member("home_a", owner_id)
    _assert_session_reads(owner, origin_url, message_id, {}, 404)


def test_failed_intent_has_focused_conflict_and_new_intent_succeeds(
    client, job_db, tmp_path
) -> None:
    helpers.register_fake_agent(client, tmp_path)
    _workspace(client, "home_a", "Home A")
    _workspace(client, "home_b", "Home B")
    owner, owner_id = helpers.member_client(client, "failed-replay-owner")
    for workspace_id in ("home_a", "home_b"):
        job_db.upsert_workspace_member(workspace_id, owner_id, "editor")
    session_id = helpers.create_session(owner, "home_a")
    claim = job_db.claim_studio_chat_home_switch(
        session_id,
        "home_a",
        "failed-replay",
        "home_b",
        1,
        startup_attempt_id="attempt-failed-replay",
    )
    assert claim["outcome"] == "claimed"
    assert job_db.fail_studio_chat_home_switch(
        session_id, "failed-replay", "home_a", 1, "attempt-failed-replay"
    )
    resumed = owner.post(f"{helpers.url('home_a', session_id)}/resume")
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["session"]["status"] == "idle"

    failed = _switch(owner, "home_a", session_id, "home_b", 1, "failed-replay")
    assert failed.status_code == 409
    assert failed.json()["detail"]["code"] == "home_switch_intent_failed"
    assert "new intent" in failed.json()["detail"]["message"]

    drift = _switch(owner, "home_a", session_id, "home_b", 2, "failed-replay")
    stale = _switch(owner, "home_a", session_id, "home_b", 2, "generic-stale")
    for response in (drift, stale):
        assert response.status_code == 409
        assert response.json()["detail"] != {
            "code": "home_switch_intent_failed",
            "message": "Home switch intent failed; retry with a new intent",
        }

    switched = _switch(owner, "home_a", session_id, "home_b", 1, "replacement-intent")
    assert switched.status_code == 200, switched.text
    assert switched.json()["session"]["home_workspace_id"] == "home_b"
    assert switched.json()["session"]["home_generation"] == 2
    applied = _switch(owner, "home_a", session_id, "home_b", 1, "replacement-intent")
    assert applied.status_code == 200
    assert applied.json()["session"]["home_generation"] == 2
