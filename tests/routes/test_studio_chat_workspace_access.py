"""Real-API coverage for full-session Studio chat workspace reads."""

from __future__ import annotations

from server.app.auth.scoped_tokens import mint_scoped_token


def _member(client, username: str):
    password = "member-password-1"
    response = client.post("/api/users", json={"username": username, "password": password})
    assert response.status_code == 201, response.text
    user_id = response.json()["id"]
    session = client.__class__(client.app)
    response = session.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    session.headers["x-agent-legion-request"] = "1"
    return session, user_id


def _workspace(client, workspace_id: str, name: str) -> None:
    response = client.post("/api/workspaces", json={"id": workspace_id, "name": name})
    assert response.status_code == 200, response.text


def test_workspace_discovery_and_request_reads_recheck_current_roles(client, job_db) -> None:
    _workspace(client, "studio_home", "Studio Home")
    _workspace(client, "studio_target", "Studio Target")
    editor, editor_id = _member(client, "studio-editor")
    viewer, viewer_id = _member(client, "studio-viewer")
    for workspace_id in ("studio_home", "studio_target"):
        job_db.upsert_workspace_member(workspace_id, editor_id, "editor")
        job_db.upsert_workspace_member(workspace_id, viewer_id, "viewer")

    for session, role in ((editor, "editor"), (viewer, "viewer")):
        response = session.get("/api/workspaces/studio_home/studio-chat/accessible-workspaces")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["home_workspace_id"] == "studio_home"
        assert {row["id"]: row["effective_role"] for row in body["workspaces"]} == {
            "studio_home": role,
            "studio_target": role,
        }
        workflow = session.get(
            "/api/workspaces/studio_home/studio-chat/target-workspaces/studio_target/workflow/active"
        )
        assert workflow.status_code == 200, workflow.text
        assert workflow.json()["state"] == "empty"

    admin = client.get("/api/workspaces/studio_home/studio-chat/accessible-workspaces")
    assert admin.status_code == 200
    assert all(row["effective_role"] == "admin" for row in admin.json()["workspaces"])

    token = mint_scoped_token(job_db, editor_id, workspace_id="studio_home")
    created = editor.post(
        "/api/studio-agent/tools/target-workspaces/studio_target/action-requests",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "action": {
                "kind": "run_create",
                "items": [{"type": "text", "filename": "one.txt", "content": "one"}],
            },
            "idempotency_key": "studio-chat-workspace-read-v1",
        },
    )
    assert created.status_code == 200, created.text
    request_id = created.json()["request"]["id"]
    path = f"/api/workspaces/studio_home/studio-chat/action-requests/{request_id}"
    assert editor.get(path).status_code == 200
    assert viewer.get(path).status_code == 404
    assert client.get(path).status_code == 404

    job_db.upsert_workspace_member("studio_target", editor_id, "viewer")
    downgraded = editor.get(path)
    assert downgraded.status_code == 200
    confirm = editor.post(
        f"/api/studio-agent/action-requests/{request_id}/confirm",
        json={
            "expected_payload_hash": downgraded.json()["request"]["payload_hash"],
            "expected_version": downgraded.json()["request"]["version"],
            "confirmation_key": "downgraded-confirm-v1",
        },
    )
    assert confirm.status_code == 403

    job_db.delete_workspace_member("studio_target", editor_id)
    assert editor.get(path).status_code == 404
    assert (
        viewer.get(
            "/api/workspaces/studio_home/studio-chat/target-workspaces/missing/workflow/active"
        ).status_code
        == 404
    )


def test_scoped_token_cannot_use_full_session_workspace_reads(client, job_db) -> None:
    _workspace(client, "studio_home", "Studio Home")
    editor, editor_id = _member(client, "studio-scoped-reader")
    job_db.upsert_workspace_member("studio_home", editor_id, "editor")
    token = mint_scoped_token(job_db, editor_id, workspace_id="studio_home")
    response = editor.get(
        "/api/workspaces/studio_home/studio-chat/accessible-workspaces",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 403


def test_action_request_read_exposes_accepted_key_only_to_full_session_owner(
    client, job_db
) -> None:
    _workspace(client, "studio_home", "Studio Home")
    _workspace(client, "studio_target", "Studio Target")
    editor, editor_id = _member(client, "studio-recovery-reader")
    job_db.upsert_workspace_member("studio_home", editor_id, "editor")
    job_db.upsert_workspace_member("studio_target", editor_id, "editor")
    token = mint_scoped_token(job_db, editor_id, workspace_id="studio_home")
    created = editor.post(
        "/api/studio-agent/tools/target-workspaces/studio_target/action-requests",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "action": {
                "kind": "run_create",
                "items": [{"type": "text", "filename": "one.txt", "content": "one"}],
            },
            "idempotency_key": "studio-chat-confirmation-recovery-v1",
        },
    )
    assert created.status_code == 200, created.text
    request = created.json()["request"]
    path = f"/api/workspaces/studio_home/studio-chat/action-requests/{request['id']}"
    pending = editor.get(path)
    assert pending.status_code == 200, pending.text
    assert pending.json()["request"]["confirmation_key"] is None

    outcome, claimed = job_db.claim_studio_agent_action_request(
        request["id"],
        payload_hash=request["payload_hash"],
        expected_version=request["version"],
        confirmation_key="accepted-confirmation-key",
        confirmer_id=editor_id,
        claim_token="accepted-claim-token",
    )
    assert outcome == "claimed" and claimed is not None

    recovered = editor.get(path)
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["confirmation_key"] == "accepted-confirmation-key"
    scoped = editor.get(
        f"/api/studio-agent/tools/target-workspaces/studio_target/action-requests/{request['id']}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert scoped.status_code == 200, scoped.text
    assert scoped.json()["request"]["confirmation_key"] is None
    outsider, _ = _member(client, "studio-recovery-outsider")
    assert outsider.get(path).status_code == 404
    assert client.get(path).status_code == 404

    job_db.upsert_workspace_member("studio_target", editor_id, "viewer")
    viewer_confirming = editor.get(path)
    assert viewer_confirming.status_code == 200, viewer_confirming.text
    assert viewer_confirming.json()["request"]["status"] == "confirming"
    assert viewer_confirming.json()["request"]["confirmation_key"] is None
    resolved = job_db.resolve_studio_agent_action_request(
        request["id"], "accepted-claim-token", {"run_id": "run-accepted"}
    )
    assert resolved is not None
    viewer_confirmed = editor.get(path)
    assert viewer_confirmed.status_code == 200, viewer_confirmed.text
    assert viewer_confirmed.json()["request"]["status"] == "confirmed"
    assert viewer_confirmed.json()["request"]["confirmation_key"] is None
    confirmed_payload = viewer_confirmed.json()["request"]
    replay_body = {
        "expected_payload_hash": confirmed_payload["payload_hash"],
        "expected_version": confirmed_payload["version"],
        "confirmation_key": "accepted-confirmation-key",
    }
    confirm_path = f"/api/studio-agent/action-requests/{request['id']}/confirm"
    viewer_replay = editor.post(confirm_path, json=replay_body)
    assert viewer_replay.status_code == 403
    assert "accepted-confirmation-key" not in viewer_replay.text
    outsider_replay = outsider.post(confirm_path, json=replay_body)
    assert outsider_replay.status_code == 404
    assert "accepted-confirmation-key" not in outsider_replay.text

    job_db.upsert_workspace_member("studio_target", editor_id, "editor")
    editor_confirmed = editor.get(path)
    assert editor_confirmed.status_code == 200, editor_confirmed.text
    assert editor_confirmed.json()["request"]["confirmation_key"] == ("accepted-confirmation-key")
    editor_replay = editor.post(confirm_path, json=replay_body)
    assert editor_replay.status_code == 200, editor_replay.text
    assert editor_replay.json()["request"]["confirmation_key"] == ("accepted-confirmation-key")

    admin_id = job_db.get_user_credentials("admin")["id"]
    admin_token = mint_scoped_token(job_db, admin_id, workspace_id="studio_home")
    admin_created = client.post(
        "/api/studio-agent/tools/target-workspaces/studio_target/action-requests",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "action": {
                "kind": "run_create",
                "items": [{"type": "text", "filename": "two.txt", "content": "two"}],
            },
            "idempotency_key": "studio-chat-admin-confirmation-recovery-v1",
        },
    )
    assert admin_created.status_code == 200, admin_created.text
    admin_request = admin_created.json()["request"]
    outcome, claimed = job_db.claim_studio_agent_action_request(
        admin_request["id"],
        payload_hash=admin_request["payload_hash"],
        expected_version=admin_request["version"],
        confirmation_key="admin-accepted-key",
        confirmer_id=admin_id,
        claim_token="admin-claim-token",
    )
    assert outcome == "claimed" and claimed is not None
    admin_path = f"/api/workspaces/studio_home/studio-chat/action-requests/{admin_request['id']}"
    admin_recovered = client.get(admin_path)
    assert admin_recovered.status_code == 200, admin_recovered.text
    assert admin_recovered.json()["request"]["confirmation_key"] == "admin-accepted-key"
