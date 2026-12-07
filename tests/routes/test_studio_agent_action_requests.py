"""Permission and confirmation contract for Studio Agent action requests (#1569)."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from pydantic import ValidationError

from server.app.auth import scoped_tokens
from server.app.auth.passwords import hash_password
from server.app.jobs.queries.workspace_release_manifests import release_manifest_hash
from server.app.routes.studio_agent_action_request_contracts import StudioAgentActionRequestCreate
from server.app.services.studio_agent_action_requests import _payload_hash
from server.app.services.workspace_release_manifests import WorkspaceReleaseManifestsService

TARGET = "action-target"
OTHER = "action-other"
EMPTY_HASH = release_manifest_hash([])


def _workspace(job_db, workspace_id: str = TARGET) -> str:
    return str(job_db.create_workspace(workspace_id, workspace_id=workspace_id)["id"])


def _user(job_db, username: str, *, role: str = "member") -> str:
    return str(job_db.create_user(username, password_hash=hash_password("pw1"), role=role)["id"])


def _scoped(client, job_db, user_id: str):
    token = scoped_tokens.mint_scoped_token(job_db, user_id)
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    return scoped


def _session(client, username: str, password: str = "pw1"):
    session = client.__class__(client.app)
    response = session.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    session.headers["x-agent-legion-request"] = "1"
    return session


def _manifest_action(names: list[str] | None = None) -> dict:
    return {
        "kind": "release_manifest_update",
        "artifact_names": names or ["result.json"],
        "expected_revision": 0,
        "expected_manifest_hash": EMPTY_HASH,
    }


def _create(scoped, action: dict, key: str = "request-1", target: str = TARGET):
    return scoped.post(
        f"/api/studio-agent/tools/target-workspaces/{target}/action-requests",
        json={"action": action, "idempotency_key": key},
    )


def _confirm(client, request: dict, key: str = "confirm-1", **overrides):
    body = {
        "expected_payload_hash": request["payload_hash"],
        "expected_version": request["version"],
        "confirmation_key": key,
    }
    body.update(overrides)
    return client.post(f"/api/studio-agent/action-requests/{request['id']}/confirm", json=body)


def _counts(job_db) -> dict[str, int]:
    with job_db.read() as conn:
        return {
            table: int(conn.execute(f"select count(*) as n from {table}").fetchone()["n"])
            for table in (
                "workspace_release_manifests",
                "workspace_packages",
                "package_shares",
                "runs",
                "jobs",
            )
        }


def test_action_payload_is_strictly_discriminated_and_extra_forbidden() -> None:
    base = {
        "idempotency_key": "strict",
        "action": {"kind": "run_create", "items": [{"type": "material", "material_id": "m"}]},
    }
    assert StudioAgentActionRequestCreate.model_validate(base).action.kind == "run_create"
    for action in (
        {**base["action"], "run_id": "sneaky"},
        {"kind": "unknown", "items": []},
        {
            "kind": "run_create",
            "items": [{"type": "material", "material_id": "m", "path": "/tmp/private"}],
        },
    ):
        with pytest.raises(ValidationError):
            StudioAgentActionRequestCreate.model_validate({**base, "action": action})
    with pytest.raises(ValidationError):
        StudioAgentActionRequestCreate.model_validate({**base, "unexpected": True})


def test_scoped_only_request_surface_rejects_anonymous_full_and_machine(
    client, job_db, anon_client
) -> None:
    _workspace(job_db)
    body = {"action": _manifest_action(), "idempotency_key": "identity"}
    url = f"/api/studio-agent/tools/target-workspaces/{TARGET}/action-requests"
    assert anon_client.post(url, json=body).status_code == 401
    assert client.post(url, json=body).status_code == 403
    _token_id, api_token = client.app.state.workspace_api_token_store.issue_api_token(
        workspace_id=TARGET, label="action-request-machine"
    )
    machine = client.__class__(client.app)
    machine.headers["authorization"] = f"Bearer {api_token}"
    assert machine.post(url, json=body).status_code == 403
    assert _counts(job_db) == dict.fromkeys(_counts(job_db), 0)


@pytest.mark.parametrize("role", ["viewer", "editor", "admin"])
def test_request_role_matrix_creates_only_pending_for_editor_and_admin(
    client, job_db, role
) -> None:
    _workspace(job_db)
    user_id = _user(job_db, f"action-role-{role}", role="admin" if role == "admin" else "member")
    if role != "admin":
        job_db.upsert_workspace_member(TARGET, user_id, role)
    scoped = _scoped(client, job_db, user_id)

    response = _create(scoped, _manifest_action(), f"role-{role}")

    if role == "viewer":
        assert response.status_code == 403
        assert _counts(job_db)["workspace_release_manifests"] == 0
        with job_db.read() as conn:
            assert (
                conn.execute("select count(*) as n from studio_agent_action_requests").fetchone()[
                    "n"
                ]
                == 0
            )
        return
    assert response.status_code == 200, response.text
    request = response.json()["request"]
    assert request["status"] == "pending"
    assert request["action"]["kind"] == "release_manifest_update"
    assert request["requested_by"] == user_id
    assert request["confirmed_by"] is None
    assert _counts(job_db) == dict.fromkeys(_counts(job_db), 0)


def test_non_member_unknown_target_and_request_idor_are_indistinguishable(client, job_db) -> None:
    _workspace(job_db)
    _workspace(job_db, OTHER)
    outsider = _user(job_db, "action-outsider")
    scoped = _scoped(client, job_db, outsider)
    foreign = _create(scoped, _manifest_action(), "foreign")
    unknown = _create(scoped, _manifest_action(), "unknown", target="action-missing")
    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json() == unknown.json() == {"detail": "Workspace not found"}

    owner = _user(job_db, "action-owner", role="admin")
    request = _create(_scoped(client, job_db, owner), _manifest_action(), "owner").json()["request"]
    job_db.upsert_workspace_member(TARGET, outsider, "viewer")
    idor = scoped.get(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/action-requests/{request['id']}"
    )
    missing = scoped.get(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/action-requests/missing"
    )
    assert idor.status_code == missing.status_code == 404
    assert idor.json() == missing.json() == {"detail": "Action request not found"}


def test_manifest_confirm_rechecks_hash_and_is_double_confirm_idempotent(client, job_db) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    request = _create(scoped, _manifest_action(), "manifest-confirm").json()["request"]
    assert _counts(job_db)["workspace_release_manifests"] == 0
    assert _confirm(scoped, request).status_code == 403
    assert _confirm(client, request, expected_payload_hash="0" * 64).status_code == 409
    assert _counts(job_db)["workspace_release_manifests"] == 0

    confirmed = _confirm(client, request)

    assert confirmed.status_code == 200, confirmed.text
    receipt = confirmed.json()["request"]
    assert receipt["status"] == "confirmed"
    assert receipt["confirmed_by"] == admin_id
    assert receipt["confirmation_key"] == "confirm-1"
    assert receipt["result"]["manifest_revision"] == 1
    replay = _confirm(client, request)
    assert replay.status_code == 200
    assert replay.json()["request"]["version"] == receipt["version"]
    assert replay.json()["request"]["confirmation_key"] == "confirm-1"
    assert _confirm(client, request, key="different-confirm").status_code == 409
    assert _counts(job_db)["workspace_release_manifests"] == 1
    assert _counts(job_db)["runs"] == _counts(job_db)["jobs"] == 0


def test_expired_same_key_replay_returns_expired_not_pending(client, job_db) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    action = _manifest_action()
    job_db.create_studio_agent_action_request(
        target_workspace_id=TARGET,
        kind=action["kind"],
        requested_by=admin_id,
        idempotency_key="expired-replay",
        payload_json=json.dumps(action, sort_keys=True, separators=(",", ":")),
        payload_hash=_payload_hash(TARGET, action),
        ttl_seconds=-1,
    )

    response = _create(scoped, action, "expired-replay")

    assert response.status_code == 200, response.text
    assert response.json()["request"]["status"] == "expired"
    assert _counts(job_db)["workspace_release_manifests"] == 0


def test_same_key_same_payload_replays_and_changed_payload_conflicts(client, job_db) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    first = _create(scoped, _manifest_action(), "same-key")
    replay = _create(scoped, _manifest_action(), "same-key")
    changed = _create(scoped, _manifest_action(["report.md"]), "same-key")
    assert first.status_code == replay.status_code == 200
    assert first.json()["request"]["id"] == replay.json()["request"]["id"]
    assert changed.status_code == 409
    with job_db.read() as conn:
        assert (
            conn.execute("select count(*) as n from studio_agent_action_requests").fetchone()["n"]
            == 1
        )


def test_demotion_blocks_confirm_until_current_role_is_restored(client, job_db) -> None:
    _workspace(job_db)
    user_id = _user(job_db, "action-demoted")
    job_db.upsert_workspace_member(TARGET, user_id, "editor")
    scoped = _scoped(client, job_db, user_id)
    session = _session(client, "action-demoted")
    request = _create(scoped, _manifest_action(), "demotion").json()["request"]

    session.headers.pop("x-agent-legion-request")
    assert _confirm(session, request).status_code == 403
    session.headers["x-agent-legion-request"] = "1"
    job_db.upsert_workspace_member(TARGET, user_id, "viewer")
    assert _confirm(session, request).status_code == 403
    assert _counts(job_db)["workspace_release_manifests"] == 0
    job_db.delete_workspace_member(TARGET, user_id)
    assert _confirm(session, request).status_code == 404
    job_db.upsert_workspace_member(TARGET, user_id, "editor")
    assert _confirm(session, request).status_code == 200
    assert _counts(job_db)["workspace_release_manifests"] == 1


def test_cancel_requires_csrf_and_never_executes_the_action(client, job_db) -> None:
    _workspace(job_db)
    user_id = _user(job_db, "action-cancel")
    job_db.upsert_workspace_member(TARGET, user_id, "editor")
    scoped = _scoped(client, job_db, user_id)
    session = _session(client, "action-cancel")
    request = _create(scoped, _manifest_action(), "cancel").json()["request"]
    body = {
        "expected_payload_hash": request["payload_hash"],
        "expected_version": request["version"],
    }
    session.headers.pop("x-agent-legion-request")
    assert (
        session.post(
            f"/api/studio-agent/action-requests/{request['id']}/cancel", json=body
        ).status_code
        == 403
    )
    session.headers["x-agent-legion-request"] = "1"
    cancelled = session.post(f"/api/studio-agent/action-requests/{request['id']}/cancel", json=body)
    assert cancelled.status_code == 200
    assert cancelled.json()["request"]["status"] == "cancelled"
    assert _confirm(session, request).status_code == 409
    assert _counts(job_db) == dict.fromkeys(_counts(job_db), 0)


def test_scoped_direct_business_api_stays_forbidden(client, job_db) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    response = scoped.put(
        f"/api/workspaces/{TARGET}/release-manifest",
        json={"artifact_names": ["result.json"], "expected_revision": 0},
    )
    assert response.status_code == 403
    assert _counts(job_db)["workspace_release_manifests"] == 0


def test_manifest_receipt_recovery_uses_history_after_later_revision(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    request = _create(scoped, _manifest_action(), "manifest-history-recovery").json()["request"]
    app_db = client.app.state.job_db
    original = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("simulated post-manifest crash")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="simulated post-manifest crash"):
        _confirm(client, request)
    WorkspaceReleaseManifestsService(job_db).update(
        TARGET,
        artifact_names=["report.md"],
        expected_revision=1,
        created_by="user:another-human",
    )
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original)
    original_history = WorkspaceReleaseManifestsService.list_revisions

    def fail_history(*args, **kwargs):
        raise RuntimeError("manifest recovery history failed")

    monkeypatch.setattr(WorkspaceReleaseManifestsService, "list_revisions", fail_history)
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )
    with pytest.raises(RuntimeError, match="manifest recovery history failed"):
        _confirm(client, request)
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "confirming"
    cancelled = client.post(
        f"/api/studio-agent/action-requests/{request['id']}/cancel",
        json={
            "expected_payload_hash": request["payload_hash"],
            "expected_version": current["version"],
        },
    )
    assert cancelled.status_code == 409, cancelled.text
    assert len(original_history(WorkspaceReleaseManifestsService(job_db), TARGET)) == 2
    monkeypatch.setattr(WorkspaceReleaseManifestsService, "list_revisions", original_history)
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["confirmation_key"] == "confirm-1"
    assert recovered.json()["request"]["result"]["manifest_revision"] == 1
    assert len(WorkspaceReleaseManifestsService(job_db).list_revisions(TARGET)) == 2


def test_malformed_business_ids_fail_before_request_or_domain_effects(client, job_db) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    package = {
        "kind": "release_package_create",
        "job_ids": ["bad\x00job"],
        "expected_release_manifest_revision": 0,
        "expected_release_manifest_hash": EMPTY_HASH,
    }
    run = {
        "kind": "run_create",
        "items": [{"type": "material", "material_id": "bad\x00material"}],
    }
    assert _create(scoped, package, "malformed-package").status_code == 404
    assert _create(scoped, run, "malformed-run").status_code == 400
    with job_db.read() as conn:
        assert (
            conn.execute("select count(*) as n from studio_agent_action_requests").fetchone()["n"]
            == 0
        )
    assert _counts(job_db) == dict.fromkeys(_counts(job_db), 0)


def test_concurrent_double_confirm_has_one_winner_and_one_revision(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    request = _create(scoped, _manifest_action(), "concurrent-confirm").json()["request"]
    original = WorkspaceReleaseManifestsService.update
    update_started = Event()
    finish_update = Event()

    def blocked_update(self, *args, **kwargs):
        update_started.set()
        assert finish_update.wait(timeout=10)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(WorkspaceReleaseManifestsService, "update", blocked_update)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(_confirm, client, request)
        assert update_started.wait(timeout=10)
        second = pool.submit(_confirm, client, request)
        loser = second.result(timeout=10)
        assert loser.status_code == 409
        finish_update.set()
        winner = first.result(timeout=10)

    assert winner.status_code == 200, winner.text
    assert _counts(job_db)["workspace_release_manifests"] == 1
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "confirmed"
