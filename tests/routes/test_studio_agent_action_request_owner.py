"""Full-session non-owners cannot write legacy action requests (#1663)."""

from __future__ import annotations

import json

import pytest

from server.app.auth.passwords import hash_password
from server.app.services.studio_agent_action_requests import _payload_hash

_TARGET = "owner-route-target"
_SOURCE = "owner-route-source"
_ACTIONS = [
    {
        "kind": "release_manifest_update",
        "artifact_names": ["result.json"],
        "expected_revision": 0,
        "expected_manifest_hash": "a" * 64,
    },
    {
        "kind": "release_package_create",
        "job_ids": ["job-1"],
        "expected_release_manifest_revision": 0,
        "expected_release_manifest_hash": "b" * 64,
    },
    {
        "kind": "package_share_create",
        "source_workspace_id": _SOURCE,
        "source_package_id": 1,
        "expected_package_manifest_hash": "c" * 64,
    },
    {
        "kind": "run_create",
        "items": [{"type": "material", "material_id": "material-1"}],
    },
    {
        "kind": "run_expansion_resume",
        "run_id": "run-1",
        "planning_content_hash": "d" * 64,
        "items_total": 1,
    },
]


def _user(job_db, username: str) -> str:
    return str(job_db.create_user(username, password_hash=hash_password("pw1"))["id"])


def _session(client, username: str):
    session = client.__class__(client.app)
    response = session.post("/api/auth/login", json={"username": username, "password": "pw1"})
    assert response.status_code == 200, response.text
    session.headers["x-agent-legion-request"] = "1"
    return session


def _confirm(client, row: dict, *, version: int | None = None):
    return client.post(
        f"/api/studio-agent/action-requests/{row['id']}/confirm",
        json={
            "expected_payload_hash": row["payload_hash"],
            "expected_version": row["version"] if version is None else version,
            "confirmation_key": "owner-confirmation",
        },
    )


def _cancel(client, row: dict):
    return client.post(
        f"/api/studio-agent/action-requests/{row['id']}/cancel",
        json={
            "expected_payload_hash": row["payload_hash"],
            "expected_version": row["version"],
        },
    )


@pytest.mark.parametrize("actor", ["editor", "admin"])
def test_all_legacy_kinds_hide_confirm_replay_and_cancel_from_non_owners(
    client, job_db, actor: str
) -> None:
    for workspace_id in (_TARGET, _SOURCE):
        job_db.create_workspace(workspace_id, workspace_id=workspace_id)
    if actor == "editor":
        owner_id = str(job_db.get_user_credentials("admin")["id"])
        actor_id = _user(job_db, "route-other-editor")
        actor_session = _session(client, "route-other-editor")
    else:
        owner_id = _user(job_db, "route-request-owner")
        job_db.upsert_workspace_member(_TARGET, owner_id, "editor")
        job_db.upsert_workspace_member(_SOURCE, owner_id, "viewer")
        actor_id = str(job_db.get_user_credentials("admin")["id"])
        actor_session = client
    job_db.upsert_workspace_member(_TARGET, actor_id, "editor")
    job_db.upsert_workspace_member(_SOURCE, actor_id, "editor")

    for action in _ACTIONS:
        row, created = job_db.create_studio_agent_action_request(
            target_workspace_id=_TARGET,
            kind=action["kind"],
            requested_by=owner_id,
            idempotency_key=f"{actor}-{action['kind']}",
            payload_json=json.dumps(action, sort_keys=True, separators=(",", ":")),
            payload_hash=_payload_hash(_TARGET, action),
            ttl_seconds=3600,
        )
        assert created

        confirm = _confirm(actor_session, row)
        cancel = _cancel(actor_session, row)

        assert confirm.status_code == 404, (action["kind"], confirm.text)
        assert cancel.status_code == 404, (action["kind"], cancel.text)
        assert confirm.json() == cancel.json() == {"detail": "Action request not found"}
        assert job_db.get_studio_agent_action_request(row["id"])["status"] == "pending"

        outcome, claimed = job_db.claim_studio_agent_action_request(
            row["id"],
            payload_hash=row["payload_hash"],
            expected_version=row["version"],
            confirmation_key="owner-confirmation",
            confirmer_id=owner_id,
            claim_token=f"claim-{actor}-{action['kind']}",
        )
        assert outcome == "claimed"
        assert claimed is not None
        confirmed = job_db.resolve_studio_agent_action_request(
            row["id"], claimed["claim_token"], {}
        )
        assert confirmed is not None

        replay = _confirm(actor_session, row, version=confirmed["version"])

        assert replay.status_code == 404, (action["kind"], replay.text)
        assert replay.json() == {"detail": "Action request not found"}
        assert job_db.get_studio_agent_action_request(row["id"])["status"] == "confirmed"
