"""Focused release-package discovery and Share-to-run handoff contracts (#1661)."""

from __future__ import annotations

import pytest

from server.app.auth import scoped_tokens
from server.app.jobs.queries.workspace_release_manifests import release_manifest_hash
from server.app.services.job_packages import JobPackageService
from server.app.services.release_package_records import ReleasePackageRecordService
from tests.fakes.storage import FakeObjectStorage
from tests.routes.shared_resources.helpers import create_user
from tests.services.artifact_release.release_package_helpers import (
    create_job,
    put_artifact,
    set_manifest,
)

SOURCE = "run-handoff-route-source"
TARGET = "run-handoff-route-target"
OTHER = "run-handoff-route-other"


def _workspaces(client) -> None:
    for workspace_id in (SOURCE, TARGET, OTHER):
        response = client.post("/api/workspaces", json={"id": workspace_id, "name": workspace_id})
        assert response.status_code == 200, response.text


def _scoped(client, job_db, user_id: str):
    token = scoped_tokens.mint_scoped_token(job_db, user_id, origin="run", workspace_id=TARGET)
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    return scoped


def _storage(client) -> FakeObjectStorage:
    storage = FakeObjectStorage()
    client.app.state.job_artifact_objects.storage = storage
    client.app.state.materials_service.storage = storage
    return storage


def _seed_package(client, storage: FakeObjectStorage, key: str) -> tuple[int, dict]:
    job_db = client.app.state.job_db
    job = create_job(job_db, SOURCE, key)
    put_artifact(job_db, storage, job, key.encode())
    manifest = set_manifest(job_db, SOURCE, ["result.json"])
    response = client.post(
        f"/api/workspaces/{SOURCE}/jobs/package",
        json={
            "job_ids": [job["id"]],
            "idempotency_key": key,
            "expected_release_manifest_revision": manifest["revision"],
            "expected_release_manifest_hash": manifest["manifest_hash"],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["package_status"] == "ready"
    return int(response.json()["package_id"]), job


def _confirm(session, request: dict, key: str = "run-handoff-confirm"):
    return session.post(
        f"/api/studio-agent/action-requests/{request['id']}/confirm",
        json={
            "expected_payload_hash": request["payload_hash"],
            "expected_version": request["version"],
            "confirmation_key": key,
        },
    )


def _target_effects(job_db) -> dict[str, int]:
    with job_db.read() as conn:
        return {
            "shares": int(conn.execute("select count(*) as n from package_shares").fetchone()["n"]),
            "materials": int(
                conn.execute(
                    "select count(*) as n from materials where workspace_id=%s", (TARGET,)
                ).fetchone()["n"]
            ),
            "bundles": int(
                conn.execute(
                    "select count(*) as n from material_bundles where workspace_id=%s", (TARGET,)
                ).fetchone()["n"]
            ),
            "runs": int(
                conn.execute(
                    "select count(*) as n from runs where workspace_id=%s", (TARGET,)
                ).fetchone()["n"]
            ),
            "jobs": int(
                conn.execute(
                    "select count(*) as n from jobs where workspace_id=%s", (TARGET,)
                ).fetchone()["n"]
            ),
        }


def test_package_list_is_newest_first_bounded_allowlisted_and_side_effect_free(
    client, job_db, monkeypatch
) -> None:
    _workspaces(client)
    storage = _storage(client)
    older_id, _ = _seed_package(client, storage, "run-handoff-list-older")
    latest_shareable_id, _ = _seed_package(client, storage, "run-handoff-list-latest-ready")
    with job_db.write() as conn:
        building_id = int(
            conn.execute(
                "insert into workspace_packages("
                "workspace_id, path, name, job_count, size_bytes, locked, kind, status)"
                " values (%s, '/private/building', 'newest-but-building', 0, 0, 0,"
                " 'immutable', 'building') returning id",
                (SOURCE,),
            ).fetchone()["id"]
        )
    before_rows = [
        job_db.get_workspace_package(SOURCE, package_id)
        for package_id in (older_id, latest_shareable_id, building_id)
    ]
    before_objects = dict(storage.objects)
    session, user_id = create_user(
        client, "run-handoff-package-viewer", {SOURCE: "viewer", TARGET: "editor"}
    )
    del session
    scoped = _scoped(client, job_db, user_id)

    def forbidden_read_path(*args, **kwargs):
        raise AssertionError("scoped package discovery must not reconcile or clean packages")

    monkeypatch.setattr(JobPackageService, "list_workspace_packages", forbidden_read_path)
    monkeypatch.setattr(ReleasePackageRecordService, "reconcile", forbidden_read_path)
    base = f"/api/studio-agent/tools/target-workspaces/{SOURCE}/packages"

    response = scoped.get(base, params={"limit": 10})

    assert response.status_code == 200, response.text
    document = response.json()
    assert set(document) == {"packages"}
    packages = document["packages"]
    assert [package["id"] for package in packages] == [
        building_id,
        latest_shareable_id,
        older_id,
    ]
    assert [package["shareable"] for package in packages] == [False, True, True]
    assert (
        next(package for package in packages if package["shareable"])["id"] == latest_shareable_id
    )
    assert set(packages[0]) == {
        "id",
        "workspace_id",
        "name",
        "kind",
        "status",
        "video_count",
        "size_bytes",
        "created_at",
        "updated_at",
        "finished_at",
        "created_by",
        "release_manifest_revision",
        "release_manifest_hash",
        "package_manifest_hash",
        "succeeded_count",
        "failed_count",
        "error_message",
        "shareable",
    }
    for forbidden in ('"path"', "storage_key", "signed_url", "download_url", "token"):
        assert forbidden not in response.text
    limited = scoped.get(base, params={"limit": 2})
    assert limited.status_code == 200, limited.text
    assert [package["id"] for package in limited.json()["packages"]] == [
        building_id,
        latest_shareable_id,
    ]
    assert scoped.get(base, params={"limit": 0}).status_code == 422
    assert scoped.get(base, params={"limit": 101}).status_code == 422
    assert [
        job_db.get_workspace_package(SOURCE, package_id)
        for package_id in (older_id, latest_shareable_id, building_id)
    ] == before_rows
    assert storage.objects == before_objects

    _outsider_session, outsider_id = create_user(
        client, "run-handoff-package-outsider", {TARGET: "editor"}
    )
    outsider = _scoped(client, job_db, outsider_id)
    foreign = outsider.get(base)
    unknown = outsider.get(f"/api/studio-agent/tools/target-workspaces/{OTHER}-missing/packages")
    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json() == unknown.json() == {"detail": "Workspace not found"}
    job_db.delete_workspace_member(SOURCE, user_id)
    assert scoped.get(base).status_code == 404


def test_share_handoff_survives_confirm_replay_and_receipt_recovery(
    client, job_db, monkeypatch
) -> None:
    _workspaces(client)
    storage = _storage(client)
    package_id, _source_job = _seed_package(client, storage, "run-handoff-share-package")
    session, user_id = create_user(
        client, "run-handoff-share-editor", {SOURCE: "viewer", TARGET: "editor"}
    )
    scoped = _scoped(client, job_db, user_id)
    package = job_db.get_workspace_package(SOURCE, package_id)
    action = {
        "kind": "package_share_create",
        "source_workspace_id": SOURCE,
        "source_package_id": package_id,
        "expected_package_manifest_hash": package["package_manifest_hash"],
    }
    before_objects = dict(storage.objects)
    before_effects = _target_effects(job_db)
    created = scoped.post(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/action-requests",
        json={"action": action, "idempotency_key": "run-handoff-share"},
    )
    assert created.status_code == 200, created.text
    request = created.json()["request"]
    assert request["status"] == "pending"
    assert request["result"] is None
    assert storage.objects == before_objects
    assert _target_effects(job_db) == before_effects == dict.fromkeys(before_effects, 0)

    app_db = client.app.state.job_db
    original_resolve = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("simulated post-share receipt crash")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="simulated post-share receipt crash"):
        _confirm(session, request)
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original_resolve)
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )

    recovered = _confirm(session, request)

    assert recovered.status_code == 200, recovered.text
    result = recovered.json()["request"]["result"]
    assert result["share_status"] == "ready"
    assert isinstance(result["manifest_material_id"], str) and result["manifest_material_id"]
    recovered_effects = _target_effects(job_db)
    assert recovered_effects["shares"] == 1
    assert recovered_effects["materials"] > 0
    assert recovered_effects["bundles"] == 1
    replay = _confirm(session, request)
    assert replay.status_code == 200, replay.text
    assert replay.json()["request"]["result"] == result
    scoped_replay = scoped.post(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/action-requests",
        json={"action": action, "idempotency_key": "run-handoff-share"},
    )
    assert scoped_replay.status_code == 200, scoped_replay.text
    assert scoped_replay.json()["request"]["result"] == result
    agent_read = scoped.get(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/action-requests/{request['id']}"
    )
    assert agent_read.status_code == 200, agent_read.text
    assert agent_read.json()["request"]["result"] == result
    assert _target_effects(job_db) == recovered_effects

    manifest_action = {
        "kind": "release_manifest_update",
        "artifact_names": ["result.json"],
        "expected_revision": 0,
        "expected_manifest_hash": release_manifest_hash([]),
    }
    other = scoped.post(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/action-requests",
        json={"action": manifest_action, "idempotency_key": "run-handoff-non-share"},
    )
    assert other.status_code == 200, other.text
    other_confirmed = _confirm(session, other.json()["request"], "run-handoff-other-confirm")
    assert other_confirmed.status_code == 200, other_confirmed.text
    other_result = other_confirmed.json()["request"]["result"]
    assert other_result["manifest_revision"] == 1
    assert other_result.get("manifest_material_id") is None
