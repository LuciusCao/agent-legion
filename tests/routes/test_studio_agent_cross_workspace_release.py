"""Real release-package and cross-workspace Share action-request E2E (#1569)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from server.app.auth import scoped_tokens
from server.app.jobs.queries.package_shares import PackageShareQueries
from server.app.services.job_packages import JobPackageService
from server.app.services.package_shares import service as package_share_service
from server.app.services.package_shares.service import PackageSharesService
from server.app.services.workspace_release_manifests import WorkspaceReleaseManifestsService
from tests.fakes.storage import FakeObjectStorage
from tests.routes.shared_resources.helpers import create_user
from tests.services.artifact_release.release_package_helpers import (
    create_job,
    put_artifact,
    set_manifest,
)

SOURCE = "agent-release-source"
TARGET = "agent-release-target"
OTHER = "agent-release-other"


def _scoped(client, job_db, user_id: str):
    token = scoped_tokens.mint_scoped_token(job_db, user_id)
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    return scoped


def _confirm(client, request: dict, key: str = "confirm-1", **overrides):
    body = {
        "expected_payload_hash": request["payload_hash"],
        "expected_version": request["version"],
        "confirmation_key": key,
    }
    body.update(overrides)
    return client.post(f"/api/studio-agent/action-requests/{request['id']}/confirm", json=body)


def _workspaces(client) -> None:
    for workspace_id in (SOURCE, TARGET, OTHER):
        response = client.post("/api/workspaces", json={"id": workspace_id, "name": workspace_id})
        assert response.status_code == 200, response.text


def _storage(client) -> FakeObjectStorage:
    storage = FakeObjectStorage()
    client.app.state.job_artifact_objects.storage = storage
    client.app.state.materials_service.storage = storage
    return storage


def _seed_job(client, source_id: str = "release-job"):
    job_db = client.app.state.job_db
    storage = _storage(client)
    job = create_job(job_db, SOURCE, source_id)
    put_artifact(job_db, storage, job, b"studio-agent-release")
    manifest = set_manifest(job_db, SOURCE, ["result.json"])
    return job, manifest, storage


def _seed_package(client) -> tuple[int, FakeObjectStorage]:
    job, manifest, storage = _seed_job(client)
    response = client.post(
        f"/api/workspaces/{SOURCE}/jobs/package",
        json={
            "job_ids": [job["id"]],
            "idempotency_key": "seed-release-package",
            "expected_release_manifest_revision": manifest["revision"],
            "expected_release_manifest_hash": manifest["manifest_hash"],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["package_status"] == "ready"
    return int(response.json()["package_id"]), storage


def _package_action(job: dict, manifest: dict) -> dict:
    return {
        "kind": "release_package_create",
        "job_ids": [job["id"]],
        "exclude_ids": [],
        "expected_release_manifest_revision": manifest["revision"],
        "expected_release_manifest_hash": manifest["manifest_hash"],
    }


def _share_action(job_db, package_id: int) -> dict:
    package = job_db.get_workspace_package(SOURCE, package_id)
    return {
        "kind": "package_share_create",
        "source_workspace_id": SOURCE,
        "source_package_id": package_id,
        "expected_package_manifest_hash": package["package_manifest_hash"],
    }


def _create(scoped, action: dict, key: str, target: str = TARGET):
    return scoped.post(
        f"/api/studio-agent/tools/target-workspaces/{target}/action-requests",
        json={"action": action, "idempotency_key": key},
    )


def _domain_counts(job_db) -> dict[str, int]:
    with job_db.read() as conn:
        return {
            table: int(conn.execute(f"select count(*) as n from {table}").fetchone()["n"])
            for table in ("workspace_packages", "package_shares", "materials", "material_bundles")
        }


def test_release_manifest_and_package_reads_are_allowlisted_and_target_scoped(
    client, job_db
) -> None:
    _workspaces(client)
    package_id, _storage_ = _seed_package(client)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    base = f"/api/studio-agent/tools/target-workspaces/{SOURCE}"

    manifest = scoped.get(f"{base}/release-manifest")
    history = scoped.get(f"{base}/release-manifest/revisions")
    package = scoped.get(f"{base}/packages/{package_id}")
    jobs = scoped.get(f"{base}/packages/{package_id}/jobs")
    items = scoped.get(f"{base}/packages/{package_id}/items")

    assert manifest.status_code == history.status_code == 200
    assert manifest.json()["artifact_names"] == ["result.json"]
    assert len(history.json()["revisions"]) == 1
    assert package.status_code == jobs.status_code == items.status_code == 200
    assert package.json()["shareable"] is True
    assert jobs.json()["jobs"][0]["status"] == "succeeded"
    assert items.json()["items"][0]["artifact_name"] == "result.json"
    serialized = json.dumps([package.json(), jobs.json(), items.json()])
    for forbidden in ('"path"', "storage_key", "download_url", "signed_url", "secret"):
        assert forbidden not in serialized
    assert scoped.get(f"{base}/packages/999999").status_code == 404
    other_base = f"/api/studio-agent/tools/target-workspaces/{OTHER}"
    assert scoped.get(f"{other_base}/packages/{package_id}").status_code == 404

    _outsider_session, outsider_id = create_user(client, "release-read-outsider", {})
    anonymous_member = _scoped(client, job_db, outsider_id)
    assert anonymous_member.get(f"{base}/release-manifest").status_code == 404


def test_package_create_request_has_zero_effects_until_full_confirmation(client, job_db) -> None:
    _workspaces(client)
    job, manifest, storage = _seed_job(client)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    before_objects = dict(storage.objects)

    response = _create(scoped, _package_action(job, manifest), "package-create", target=SOURCE)

    assert response.status_code == 200, response.text
    request = response.json()["request"]
    assert request["status"] == "pending"
    assert storage.objects == before_objects
    assert _domain_counts(job_db)["workspace_packages"] == 0
    assert (
        scoped.post(
            f"/api/workspaces/{SOURCE}/jobs/package",
            json={"job_ids": [job["id"]], "idempotency_key": "scoped-direct"},
        ).status_code
        == 403
    )

    confirmed = _confirm(client, request)

    assert confirmed.status_code == 200, confirmed.text
    receipt = confirmed.json()["request"]
    assert receipt["status"] == "confirmed"
    assert receipt["result"]["package_status"] == "ready"
    package_id = receipt["result"]["package_id"]
    assert _domain_counts(job_db)["workspace_packages"] == 1
    replay = _confirm(client, request)
    assert replay.status_code == 200
    assert replay.json()["request"]["result"]["package_id"] == package_id
    assert _domain_counts(job_db)["workspace_packages"] == 1


def test_package_manifest_drift_rejects_without_package_and_returns_pending(client, job_db) -> None:
    _workspaces(client)
    job, manifest, _storage_ = _seed_job(client)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    request = _create(
        scoped, _package_action(job, manifest), "package-drift", target=SOURCE
    ).json()["request"]
    set_manifest(job_db, SOURCE, ["result.json", "report.md"])

    rejected = _confirm(client, request)

    assert rejected.status_code == 409
    assert _domain_counts(job_db)["workspace_packages"] == 0
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "pending"


def test_empty_package_selection_returns_pending_for_retry_and_cancel(client, job_db) -> None:
    _workspaces(client)
    job, manifest, _storage_ = _seed_job(client)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    action = _package_action(job, manifest)
    del action["job_ids"]
    action["filter"] = {"status": "no-such-job-status"}
    request = _create(scoped, action, "package-empty-filter", target=SOURCE).json()["request"]

    rejected = _confirm(client, request)

    assert rejected.status_code == 400
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "pending"
    retried = _confirm(
        client,
        {**request, "version": current["version"]},
        key="confirm-1",
    )
    assert retried.status_code == 400
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "pending"
    cancelled = client.post(
        f"/api/studio-agent/action-requests/{request['id']}/cancel",
        json={
            "expected_payload_hash": request["payload_hash"],
            "expected_version": current["version"],
        },
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["request"]["status"] == "cancelled"
    assert _domain_counts(job_db)["workspace_packages"] == 0


def test_unknown_package_error_keeps_confirming(client, job_db, monkeypatch) -> None:
    _workspaces(client)
    job, manifest, _storage_ = _seed_job(client)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    request = _create(
        scoped, _package_action(job, manifest), "package-unknown-error", target=SOURCE
    ).json()["request"]

    def fail_dispatch(*args, **kwargs):
        raise RuntimeError("unknown commit outcome")

    monkeypatch.setattr(JobPackageService, "package_dispatch", fail_dispatch)
    with pytest.raises(RuntimeError, match="unknown commit outcome"):
        _confirm(client, request)

    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "confirming"
    assert _domain_counts(job_db)["workspace_packages"] == 0


def test_package_receipt_crash_recovers_without_a_second_package(
    client, job_db, monkeypatch
) -> None:
    _workspaces(client)
    job, manifest, _storage_ = _seed_job(client)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    request = _create(
        scoped, _package_action(job, manifest), "package-crash", target=SOURCE
    ).json()["request"]
    app_db = client.app.state.job_db
    original = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("simulated post-package crash")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="simulated post-package crash"):
        _confirm(client, request)
    assert _domain_counts(job_db)["workspace_packages"] == 1
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original)
    original_get = app_db.get_release_package_by_idempotency

    def fail_get(*args, **kwargs):
        raise RuntimeError("package recovery idempotency query failed")

    monkeypatch.setattr(app_db, "get_release_package_by_idempotency", fail_get)
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )
    with pytest.raises(RuntimeError, match="package recovery idempotency query failed"):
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
    assert _domain_counts(job_db)["workspace_packages"] == 1
    monkeypatch.setattr(app_db, "get_release_package_by_idempotency", original_get)
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["status"] == "confirmed"
    assert _domain_counts(job_db)["workspace_packages"] == 1


def test_share_requires_source_viewer_target_editor_and_confirm_is_idempotent(
    client, job_db
) -> None:
    _workspaces(client)
    package_id, storage = _seed_package(client)
    session, user_id = create_user(
        client, "agent-share-editor", {SOURCE: "viewer", TARGET: "editor"}
    )
    scoped = _scoped(client, job_db, user_id)
    action = _share_action(job_db, package_id)
    before_objects = dict(storage.objects)

    response = _create(scoped, action, "share-confirmed")

    assert response.status_code == 200, response.text
    request = response.json()["request"]
    assert storage.objects == before_objects
    assert _domain_counts(job_db) == {
        "workspace_packages": 1,
        "package_shares": 0,
        "materials": 0,
        "material_bundles": 0,
    }
    job_db.delete_workspace_member(SOURCE, user_id)
    assert _confirm(session, request).status_code == 404
    assert _domain_counts(job_db)["package_shares"] == 0
    job_db.upsert_workspace_member(SOURCE, user_id, "viewer")

    confirmed = _confirm(session, request)

    assert confirmed.status_code == 200, confirmed.text
    result = confirmed.json()["request"]["result"]
    assert result["share_status"] == "ready"
    assert confirmed.json()["request"]["confirmed_by"] == user_id
    counts = _domain_counts(job_db)
    assert counts["package_shares"] == 1
    assert counts["materials"] > 0
    assert counts["material_bundles"] == 1
    replay = _confirm(session, request)
    assert replay.status_code == 200
    assert replay.json()["request"]["result"]["share_id"] == result["share_id"]
    assert _domain_counts(job_db) == counts


def test_copying_share_receipt_does_not_confirm_until_ready(client, job_db, monkeypatch) -> None:
    _workspaces(client)
    package_id, storage = _seed_package(client)
    session, user_id = create_user(
        client, "agent-share-copying-editor", {SOURCE: "viewer", TARGET: "editor"}
    )
    scoped = _scoped(client, job_db, user_id)
    request = _create(scoped, _share_action(job_db, package_id), "share-copying").json()["request"]
    business_key = f"studio-agent-action:{request['id']}"
    created_by = f"user:{user_id}:studio-agent-action:{request['id']}"

    class SimulatedProcessExit(BaseException):
        pass

    def crash_before_publish(*args, **kwargs):
        raise SimulatedProcessExit

    original_check_copies = package_share_service.check_material_copies
    monkeypatch.setattr(package_share_service, "check_material_copies", crash_before_publish)
    with pytest.raises(SimulatedProcessExit):
        PackageSharesService(job_db, storage).share(
            SOURCE,
            package_id,
            target_workspace_id=TARGET,
            idempotency_key=business_key,
            created_by=created_by,
        )
    receipt = PackageShareQueries(job_db).get_by_key(SOURCE, business_key)
    assert receipt is not None
    assert receipt["status"] == "copying"
    with job_db.write() as conn:
        conn.execute(
            "update package_shares set claim_token='active-copy',"
            " claimed_at=current_timestamp where id=%s",
            (receipt["id"],),
        )
    counts = _domain_counts(job_db)
    copy_attempts = 0
    original_share = PackageSharesService.share

    def monitored_share(self, *args, **kwargs):
        nonlocal copy_attempts
        copy_attempts += 1
        return original_share(self, *args, **kwargs)

    monkeypatch.setattr(PackageSharesService, "share", monitored_share)

    interrupted = _confirm(session, request)

    assert interrupted.status_code == 409, interrupted.text
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "confirming"
    assert json.loads(str(current["result_json"] or "{}")) == {}
    assert _domain_counts(job_db) == counts
    assert copy_attempts == 1

    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )
    repeated = _confirm(session, request)
    assert repeated.status_code == 409, repeated.text
    assert copy_attempts == 2
    current = job_db.get_studio_agent_action_request(request["id"])
    cancelled = session.post(
        f"/api/studio-agent/action-requests/{request['id']}/cancel",
        json={
            "expected_payload_hash": request["payload_hash"],
            "expected_version": current["version"],
        },
    )
    assert cancelled.status_code == 409, cancelled.text
    job_db.delete_workspace_member(TARGET, user_id)
    assert _confirm(session, request).status_code == 404
    job_db.upsert_workspace_member(TARGET, user_id, "editor")
    assert copy_attempts == 2
    assert _domain_counts(job_db) == counts

    with job_db.write() as conn:
        conn.execute(
            "update package_shares"
            " set claimed_at=current_timestamp - interval '901 seconds' where id=%s",
            (receipt["id"],),
        )
    monkeypatch.setattr(package_share_service, "check_material_copies", original_check_copies)
    completed = PackageSharesService(job_db, storage).share(
        SOURCE,
        package_id,
        target_workspace_id=TARGET,
        idempotency_key=business_key,
        created_by=created_by,
    )
    assert completed["status"] == "ready"
    assert completed["generation"] == int(receipt["generation"]) + 1
    assert copy_attempts == 3
    completed_counts = _domain_counts(job_db)

    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )
    recovered = _confirm(session, request)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["status"] == "confirmed"
    assert recovered.json()["request"]["result"]["share_id"] == receipt["id"]
    assert recovered.json()["request"]["result"]["share_status"] == "ready"
    assert copy_attempts == 4
    assert _domain_counts(job_db) == completed_counts
    replayed = _confirm(session, request)
    assert replayed.status_code == 200, replayed.text
    assert replayed.json()["request"]["result"]["share_id"] == receipt["id"]
    assert copy_attempts == 4
    assert _domain_counts(job_db) == completed_counts


def test_share_receipt_recovery_query_failure_stays_confirming(client, job_db, monkeypatch) -> None:
    _workspaces(client)
    package_id, _storage = _seed_package(client)
    session, user_id = create_user(
        client, "agent-share-recovery-editor", {SOURCE: "viewer", TARGET: "editor"}
    )
    scoped = _scoped(client, job_db, user_id)
    request = _create(scoped, _share_action(job_db, package_id), "share-recovery-query").json()[
        "request"
    ]
    app_db = client.app.state.job_db
    original_resolve = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("simulated post-share crash")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="simulated post-share crash"):
        _confirm(session, request)
    counts = _domain_counts(job_db)
    assert counts["package_shares"] == 1
    accepted_share = PackageShareQueries(job_db).get_by_key(
        SOURCE, f"studio-agent-action:{request['id']}"
    )
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original_resolve)
    original_get = PackageShareQueries.get_by_key

    def fail_get(*args, **kwargs):
        raise RuntimeError("share recovery key query failed")

    monkeypatch.setattr(PackageShareQueries, "get_by_key", fail_get)
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )
    with pytest.raises(RuntimeError, match="share recovery key query failed"):
        _confirm(session, request)

    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "confirming"
    cancelled = session.post(
        f"/api/studio-agent/action-requests/{request['id']}/cancel",
        json={
            "expected_payload_hash": request["payload_hash"],
            "expected_version": current["version"],
        },
    )
    assert cancelled.status_code == 409, cancelled.text
    assert _domain_counts(job_db) == counts
    monkeypatch.setattr(PackageShareQueries, "get_by_key", original_get)
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )
    recovered = _confirm(session, request)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["result"]["share_id"] == accepted_share["id"]
    assert _domain_counts(job_db) == counts


def test_share_copying_receipt_waits_for_stale_copy_reclaim(client, job_db, monkeypatch) -> None:
    _workspaces(client)
    package_id, _storage = _seed_package(client)
    session, user_id = create_user(
        client, "agent-share-copying-editor", {SOURCE: "viewer", TARGET: "editor"}
    )
    scoped = _scoped(client, job_db, user_id)
    request = _create(scoped, _share_action(job_db, package_id), "share-copying-recovery").json()[
        "request"
    ]
    original_claim = PackageShareQueries.claim

    def crash_claim(*args, **kwargs):
        original_claim(*args, **kwargs)
        raise RuntimeError("simulated post-share-copy crash")

    monkeypatch.setattr(PackageShareQueries, "claim", crash_claim)
    with pytest.raises(RuntimeError, match="simulated post-share-copy crash"):
        _confirm(session, request)
    accepted_share = PackageShareQueries(job_db).get_by_key(
        SOURCE, f"studio-agent-action:{request['id']}"
    )
    counts = _domain_counts(job_db)
    assert accepted_share["status"] == "copying"
    monkeypatch.setattr(PackageShareQueries, "claim", original_claim)
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )

    recovered = _confirm(session, request)

    assert recovered.status_code == 409, recovered.text
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "confirming"
    cancelled = session.post(
        f"/api/studio-agent/action-requests/{request['id']}/cancel",
        json={
            "expected_payload_hash": request["payload_hash"],
            "expected_version": current["version"],
        },
    )
    assert cancelled.status_code == 409, cancelled.text
    assert _domain_counts(job_db) == counts
    with job_db.write() as conn:
        conn.execute(
            "update package_shares"
            " set claimed_at=current_timestamp - interval '16 minutes' where id=%s",
            (accepted_share["id"],),
        )
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )

    reclaimed = _confirm(session, request)

    assert reclaimed.status_code == 200, reclaimed.text
    assert reclaimed.json()["request"]["result"]["share_status"] == "ready"
    assert reclaimed.json()["request"]["result"]["share_id"] == accepted_share["id"]
    completed_counts = _domain_counts(job_db)
    assert completed_counts["package_shares"] == counts["package_shares"]
    assert completed_counts["workspace_packages"] == counts["workspace_packages"]
    assert completed_counts["material_bundles"] == 1
    replayed = _confirm(session, request)
    assert replayed.status_code == 200, replayed.text
    assert _domain_counts(job_db) == completed_counts


def test_share_confused_deputy_and_scoped_direct_write_are_refused(client, job_db) -> None:
    _workspaces(client)
    package_id, storage = _seed_package(client)
    action = _share_action(job_db, package_id)
    target_viewer, target_viewer_id = create_user(
        client, "agent-share-target-viewer", {SOURCE: "editor", TARGET: "viewer"}
    )
    source_outsider, source_outsider_id = create_user(
        client, "agent-share-source-outsider", {TARGET: "editor"}
    )
    before_objects = dict(storage.objects)

    viewer_response = _create(
        _scoped(client, job_db, target_viewer_id), action, "target-viewer-share"
    )
    outsider_response = _create(
        _scoped(client, job_db, source_outsider_id), action, "source-outsider-share"
    )

    assert viewer_response.status_code == 403
    assert outsider_response.status_code == 404
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped_admin = _scoped(client, job_db, admin_id)
    direct = scoped_admin.post(
        f"/api/workspaces/{SOURCE}/packages/{package_id}/shares",
        json={"target_workspace_id": TARGET, "idempotency_key": "scoped-direct-share"},
    )
    assert direct.status_code == 403
    assert storage.objects == before_objects
    assert _domain_counts(job_db)["package_shares"] == 0
    assert _domain_counts(job_db)["materials"] == 0


def test_mcp_manifest_request_uses_real_api_and_still_needs_human_confirm(
    client, job_db, monkeypatch
) -> None:
    _workspaces(client)
    _job, manifest, _storage_ = _seed_job(client)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    token = scoped_tokens.mint_scoped_token(job_db, admin_id)
    from server.app.mcp_server.config import McpServerConfig
    from server.app.mcp_server.server import create_mcp_server

    api_base = "http://action-request.test"

    class LoopbackClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, method, url, json=None, headers=None):
            response = client.request(
                method, url.removeprefix(api_base), json=json, headers=headers
            )
            return SimpleNamespace(status_code=response.status_code, text=response.text)

    monkeypatch.setattr("server.app.mcp_server.tool_client.httpx.AsyncClient", LoopbackClient)
    server = create_mcp_server(McpServerConfig(api_base=api_base, token=token))

    def call(name: str, args: dict) -> dict:
        blocks = asyncio.run(server.call_tool(name, args))
        text = "".join(block.text for block in blocks if block.type == "text")
        return json.loads(text)

    response = call(
        "request_release_manifest_update",
        {
            "target_workspace_id": SOURCE,
            "artifact_names": ["result.json", "report.md"],
            "expected_revision": manifest["revision"],
            "expected_manifest_hash": manifest["manifest_hash"],
            "idempotency_key": "real-mcp-manifest",
        },
    )

    request = response["request"]
    assert request["status"] == "pending"
    assert len(WorkspaceReleaseManifestsService(job_db).list_revisions(SOURCE)) == 1
    status = call(
        "get_target_action_request",
        {"target_workspace_id": SOURCE, "request_id": request["id"]},
    )
    assert status["request"]["id"] == request["id"]
    confirmed = _confirm(client, request)
    assert confirmed.status_code == 200, confirmed.text
    assert len(WorkspaceReleaseManifestsService(job_db).list_revisions(SOURCE)) == 2
