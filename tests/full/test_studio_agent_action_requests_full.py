"""Full runtime evidence for Studio Agent cross-workspace action requests."""

from __future__ import annotations

import pytest

from server.app.auth import scoped_tokens
from tests.fakes.storage import FakeObjectStorage
from tests.routes.shared_resources.helpers import create_user
from tests.services.artifact_release.release_package_helpers import (
    create_job,
    put_artifact,
    set_manifest,
)

SOURCE = "full-agent-share-source"
TARGET = "full-agent-share-target"
OTHER = "full-agent-share-other"


def _workspaces(client) -> None:
    for workspace_id in (SOURCE, TARGET, OTHER):
        response = client.post("/api/workspaces", json={"id": workspace_id, "name": workspace_id})
        assert response.status_code == 200, response.text


def _seed_package(client):
    storage = FakeObjectStorage()
    client.app.state.job_artifact_objects.storage = storage
    client.app.state.materials_service.storage = storage
    job_db = client.app.state.job_db
    job = create_job(job_db, SOURCE, "full-share-job")
    put_artifact(job_db, storage, job, b"full-agent-share")
    manifest = set_manifest(job_db, SOURCE, ["result.json"])
    response = client.post(
        f"/api/workspaces/{SOURCE}/jobs/package",
        json={
            "job_ids": [job["id"]],
            "idempotency_key": "full-share-seed-package",
            "expected_release_manifest_revision": manifest["revision"],
            "expected_release_manifest_hash": manifest["manifest_hash"],
        },
    )
    assert response.status_code == 200, response.text
    return int(response.json()["package_id"]), storage


def _share_action(job_db, package_id: int) -> dict:
    package = job_db.get_workspace_package(SOURCE, package_id)
    return {
        "kind": "package_share_create",
        "source_workspace_id": SOURCE,
        "source_package_id": package_id,
        "expected_package_manifest_hash": package["package_manifest_hash"],
    }


def _create(scoped, action: dict, key: str):
    return scoped.post(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/action-requests",
        json={"action": action, "idempotency_key": key},
    )


def _domain_counts(job_db) -> dict[str, int]:
    with job_db.read() as conn:
        return {
            table: int(conn.execute(f"select count(*) as n from {table}").fetchone()["n"])
            for table in ("workspace_packages", "package_shares", "materials", "material_bundles")
        }


def _scoped(client, job_db, user_id: str):
    token = scoped_tokens.mint_scoped_token(job_db, user_id)
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    return scoped


def _confirm(client, request: dict):
    return client.post(
        f"/api/studio-agent/action-requests/{request['id']}/confirm",
        json={
            "expected_payload_hash": request["payload_hash"],
            "expected_version": request["version"],
            "confirmation_key": "full-share-confirm",
        },
    )


@pytest.mark.full_gate
def test_share_pending_confirm_and_replay_preserve_target_effects(client, job_db) -> None:
    _workspaces(client)
    package_id, storage = _seed_package(client)
    session, user_id = create_user(
        client, "full-agent-share-editor", {SOURCE: "viewer", TARGET: "editor"}
    )
    scoped = _scoped(client, job_db, user_id)
    before_objects = dict(storage.objects)

    response = _create(scoped, _share_action(job_db, package_id), "full-share-request")

    assert response.status_code == 200, response.text
    request = response.json()["request"]
    assert request["status"] == "pending"
    assert storage.objects == before_objects
    assert _domain_counts(job_db)["package_shares"] == 0
    assert _domain_counts(job_db)["materials"] == 0

    confirmed = _confirm(session, request)

    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["request"]["confirmed_by"] == user_id
    assert confirmed.json()["request"]["confirmation_key"] == "full-share-confirm"
    assert confirmed.json()["request"]["result"]["share_status"] == "ready"
    counts = _domain_counts(job_db)
    assert counts["package_shares"] == 1
    assert counts["materials"] > 0
    assert counts["material_bundles"] == 1
    replay = _confirm(session, request)
    assert replay.status_code == 200, replay.text
    assert replay.json()["request"]["confirmation_key"] == "full-share-confirm"
    assert (
        replay.json()["request"]["result"]["share_id"]
        == (confirmed.json()["request"]["result"]["share_id"])
    )
    assert _domain_counts(job_db) == counts
