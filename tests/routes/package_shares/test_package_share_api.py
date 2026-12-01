from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import pytest
from botocore.exceptions import ClientError

from server.app.storage import ObjectHead
from tests.fakes.storage import FakeObjectStorage
from tests.routes.shared_resources.helpers import create_user
from tests.services.artifact_release.release_package_helpers import (
    _completion_failure_setup,
    _package_paths,
    create_job,
    make_service,
    put_artifact,
    set_manifest,
)
from tests.services.package_shares.helpers import SOURCE_WS, TARGET_WS

THIRD_WS = "package-share-third"


def _workspace(client, workspace_id: str) -> None:
    response = client.post("/api/workspaces", json={"id": workspace_id, "name": workspace_id})
    assert response.status_code == 200, response.text


def _ready_package(client, storage: FakeObjectStorage) -> int:
    _workspace(client, SOURCE_WS)
    _workspace(client, TARGET_WS)
    _workspace(client, THIRD_WS)
    client.app.state.job_artifact_objects.storage = storage
    client.app.state.materials_service.storage = storage
    job_db = client.app.state.job_db
    job = create_job(job_db, SOURCE_WS, "api-share")
    put_artifact(job_db, storage, job, b"api-package-share")
    set_manifest(job_db, SOURCE_WS, ["result.json"])
    response = client.post(
        f"/api/workspaces/{SOURCE_WS}/jobs/package",
        json={"job_ids": [job["id"]], "idempotency_key": "api-share-build"},
    )
    assert response.status_code == 200, response.text
    return int(response.json()["package_id"])


def _share_url(package_id: int, workspace_id: str = SOURCE_WS) -> str:
    return f"/api/workspaces/{workspace_id}/packages/{package_id}/shares"


def test_package_share_api_roundtrip_idempotency_and_provenance(client) -> None:
    storage = FakeObjectStorage()
    package_id = _ready_package(client, storage)
    payload = {"target_workspace_id": TARGET_WS, "idempotency_key": "api-share-1"}

    response = client.post(_share_url(package_id), json=payload)
    assert response.status_code == 200, response.text
    receipt = response.json()["share"]
    assert receipt["status"] == "ready"
    assert len(receipt["bundles"]) == 1
    assert "storage_key" not in json.dumps(response.json())
    assert client.post(_share_url(package_id), json=payload).json() == response.json()
    assert client.get(f"{_share_url(package_id)}/{receipt['id']}").json() == response.json()

    bundle = client.get(
        f"/api/workspaces/{TARGET_WS}/material-bundles/{receipt['bundles'][0]['id']}"
    )
    assert bundle.status_code == 200, bundle.text
    material_id = bundle.json()["bundle"]["members"][0]["material_id"]
    manifest = client.get(
        f"/api/workspaces/{TARGET_WS}/materials/{receipt['manifest_material_id']}"
    )
    assert manifest.status_code == 200, manifest.text
    provenance = client.get(
        f"/api/workspaces/{TARGET_WS}/materials/{material_id}/package-share-provenance"
    )
    assert provenance.status_code == 200, provenance.text
    record = provenance.json()["provenances"][0]
    assert record["source_kind"] == "release_package_item"
    assert record["details"]["source_package_id"] == package_id
    assert record["source_version"]
    conflict = client.post(
        _share_url(package_id),
        json={"target_workspace_id": THIRD_WS, "idempotency_key": "api-share-1"},
    )
    assert conflict.status_code == 409


def test_package_share_requires_source_read_and_target_edit(client) -> None:
    package_id = _ready_package(client, FakeObjectStorage())
    allowed, _ = create_user(
        client,
        "share-source-reader-target-editor",
        {SOURCE_WS: "viewer", TARGET_WS: "editor"},
    )
    target_viewer, _ = create_user(
        client,
        "share-source-editor-target-viewer",
        {SOURCE_WS: "editor", TARGET_WS: "viewer"},
    )
    source_outsider, _ = create_user(
        client,
        "share-source-outsider",
        {TARGET_WS: "editor"},
    )
    target_outsider, _ = create_user(
        client,
        "share-target-outsider",
        {SOURCE_WS: "viewer"},
    )
    target_reader, _ = create_user(client, "share-target-reader", {TARGET_WS: "viewer"})

    response = allowed.post(
        _share_url(package_id),
        json={"target_workspace_id": TARGET_WS, "idempotency_key": "allowed-share"},
    )
    assert response.status_code == 200, response.text
    receipt = response.json()["share"]
    assert (
        target_viewer.post(
            _share_url(package_id),
            json={"target_workspace_id": TARGET_WS, "idempotency_key": "viewer-denied-share"},
        ).status_code
        == 403
    )
    assert (
        target_outsider.post(
            _share_url(package_id),
            json={"target_workspace_id": TARGET_WS, "idempotency_key": "outsider-denied-share"},
        ).status_code
        == 404
    )
    assert (
        source_outsider.post(
            _share_url(package_id),
            json={"target_workspace_id": TARGET_WS, "idempotency_key": "outsider-share"},
        ).status_code
        == 404
    )
    assert target_reader.get(f"{_share_url(package_id)}/{receipt['id']}").status_code == 404
    assert allowed.get(f"{_share_url(package_id)}/{receipt['id']}").status_code == 200

    bundle = client.get(
        f"/api/workspaces/{TARGET_WS}/material-bundles/{receipt['bundles'][0]['id']}"
    )
    material_id = bundle.json()["bundle"]["members"][0]["material_id"]
    provenance_url = f"/api/workspaces/{TARGET_WS}/materials/{material_id}/package-share-provenance"
    assert target_reader.get(provenance_url).status_code == 200
    assert target_outsider.get(provenance_url).status_code == 404


def test_cancelled_package_cannot_be_shared(client) -> None:
    storage = FakeObjectStorage()
    package_id = _ready_package(client, storage)
    with client.app.state.job_db.write() as conn:
        conn.execute("update workspace_packages set status='cancelled' where id=%s", (package_id,))

    response = client.post(
        _share_url(package_id),
        json={"target_workspace_id": TARGET_WS, "idempotency_key": "cancelled-share"},
    )

    assert response.status_code == 409
    with client.app.state.job_db.read() as conn:
        assert conn.execute("select count(*) as n from package_shares").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from materials").fetchone()["n"] == 0


def _failed_ready_package(client, monkeypatch, workspace: str):
    job_db, _service, feeder, operation, package_id = _completion_failure_setup(
        client, monkeypatch, workspace
    )

    def fail_advance(_op_id, **_kwargs):
        raise RuntimeError("advance failed before commit")

    monkeypatch.setattr(job_db, "advance_job_batch_operation", fail_advance)
    return job_db, feeder, operation, package_id


def _assert_no_new_share_or_target(job_db, package_id: int, response) -> None:
    assert response.status_code == 409, response.text
    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from package_shares").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from materials").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from material_bundles").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from material_provenances").fetchone()["n"] == 0
        package = conn.execute(
            "select status, path from workspace_packages where id=%s", (package_id,)
        ).fetchone()
    assert package["status"] == "failed"
    assert package["path"] == ""


def test_share_first_after_pre_cleanup_crash_reconciles_failed_operation(
    client, monkeypatch
) -> None:
    workspace = "share-first-pre-cleanup-crash"
    job_db, feeder, operation, package_id = _failed_ready_package(client, monkeypatch, workspace)

    def fail_without_cleanup(_executors, failed_operation, message):
        job_db.fail_job_batch_operation(str(failed_operation["id"]), message[:1000])

    monkeypatch.setattr(
        "server.app.services.job_batch_operations.feeder.fail_package_operation",
        fail_without_cleanup,
    )
    assert feeder.consume_once() is True
    assert job_db.get_job_batch_operation(operation["id"])["status"] == "failed"
    assert job_db.get_workspace_package(workspace, package_id)["status"] == "ready"
    _workspace(client, TARGET_WS)
    client.app.state.materials_service.storage = client.app.state.job_artifact_objects.storage

    response = client.post(
        _share_url(package_id, workspace_id=workspace),
        json={"target_workspace_id": TARGET_WS, "idempotency_key": "share-first-crash"},
    )

    _assert_no_new_share_or_target(job_db, package_id, response)
    detail_url, legacy_url, zip_path = _package_paths(client, workspace, package_id)
    assert client.get(f"{detail_url}/download").status_code == 409
    assert client.get(legacy_url).status_code == 404
    assert not zip_path.exists()


def test_failed_cleanup_blocks_share_until_no_target_is_published(client, monkeypatch) -> None:
    workspace = "share-waits-for-failed-cleanup"
    job_db, feeder, operation, package_id = _failed_ready_package(client, monkeypatch, workspace)
    cleanup_started = Event()
    finish_cleanup = Event()

    def blocked_cleanup(*_args, **_kwargs):
        job_db.fail_job_batch_operation(str(operation["id"]), "injected feeder failure")
        cleanup_started.set()
        assert finish_cleanup.wait(timeout=10)

    monkeypatch.setattr(
        "server.app.services.job_batch_operations.feeder.fail_package_operation", blocked_cleanup
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        feeding = pool.submit(feeder.consume_once)
        assert cleanup_started.wait(timeout=10)
        assert job_db.get_job_batch_operation(operation["id"])["status"] == "failed"
        assert job_db.get_workspace_package(workspace, package_id)["status"] == "ready"
        _workspace(client, TARGET_WS)
        client.app.state.materials_service.storage = client.app.state.job_artifact_objects.storage
        sharing = pool.submit(
            client.post,
            _share_url(package_id, workspace_id=workspace),
            json={"target_workspace_id": TARGET_WS, "idempotency_key": "share-waits-cleanup"},
        )
        finish_cleanup.set()
        assert feeding.result(timeout=10) is True
        response = sharing.result(timeout=10)

    _assert_no_new_share_or_target(job_db, package_id, response)
    detail_url, legacy_url, zip_path = _package_paths(client, workspace, package_id)
    assert client.get(f"{detail_url}/download").status_code == 409
    assert client.get(legacy_url).status_code == 404
    assert not zip_path.exists()


def test_cancel_committed_during_copy_rolls_back_publication(client, monkeypatch) -> None:
    storage = FakeObjectStorage()
    package_id = _ready_package(client, storage)
    import importlib

    module = importlib.import_module("server.app.services.package_shares.service")
    original = module.copy_material_objects
    copy_started = Event()
    finish_copy = Event()

    def blocked_copy(*args):
        copy_started.set()
        assert finish_copy.wait(timeout=10)
        return original(*args)

    monkeypatch.setattr(module, "copy_material_objects", blocked_copy)
    with ThreadPoolExecutor(max_workers=2) as pool:
        sharing = pool.submit(
            client.post,
            _share_url(package_id),
            json={"target_workspace_id": TARGET_WS, "idempotency_key": "cancel-during-copy"},
        )
        assert copy_started.wait(timeout=10)
        make_service(client.app.state.job_db, client.app.state.settings, storage).builder.cancel(
            SOURCE_WS, package_id
        )
        finish_copy.set()
        response = sharing.result(timeout=10)

    assert response.status_code == 409, response.text
    with client.app.state.job_db.read() as conn:
        row = conn.execute("select id, status, error_code from package_shares").fetchone()
        assert conn.execute("select count(*) as n from materials").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from material_bundles").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from material_provenances").fetchone()["n"] == 0
    receipt = client.get(f"{_share_url(package_id)}/{row['id']}")
    assert receipt.status_code == 200
    assert receipt.json()["share"]["status"] == "failed"
    assert row["status"] == "failed"
    assert row["error_code"] == "publication_failed"


def test_operation_failure_during_active_copy_rolls_back_publication(client, monkeypatch) -> None:
    workspace = "share-operation-fails-during-copy"
    job_db, service, _feeder, operation, package_id = _completion_failure_setup(
        client, monkeypatch, workspace
    )
    package_job = job_db.list_release_package_jobs(package_id)[0]
    service.build_operation_chunk(workspace, package_id, [str(package_job["job_id"])])
    service.complete_operation(workspace, package_id)
    assert job_db.get_workspace_package(workspace, package_id)["status"] == "ready"
    _workspace(client, TARGET_WS)
    client.app.state.materials_service.storage = client.app.state.job_artifact_objects.storage
    import importlib

    module = importlib.import_module("server.app.services.package_shares.service")
    original = module.copy_material_objects
    copy_started = Event()
    finish_copy = Event()

    def blocked_copy(*args):
        copy_started.set()
        assert finish_copy.wait(timeout=10)
        return original(*args)

    monkeypatch.setattr(module, "copy_material_objects", blocked_copy)
    with ThreadPoolExecutor(max_workers=2) as pool:
        sharing = pool.submit(
            client.post,
            _share_url(package_id, workspace_id=workspace),
            json={"target_workspace_id": TARGET_WS, "idempotency_key": "operation-fails-copy"},
        )
        assert copy_started.wait(timeout=10)
        job_db.fail_job_batch_operation(str(operation["id"]), "injected operation failure")
        finish_copy.set()
        response = sharing.result(timeout=10)

    assert response.status_code == 409, response.text
    with job_db.read() as conn:
        share = conn.execute("select id, status, error_code from package_shares").fetchone()
        assert conn.execute("select count(*) as n from materials").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from material_bundles").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from material_provenances").fetchone()["n"] == 0
    assert share["status"] == "failed"
    assert share["error_code"] == "publication_failed"
    package = service.records.reconcile(job_db.get_workspace_package(workspace, package_id))
    assert package["status"] == "failed"
    detail_url, legacy_url, zip_path = _package_paths(client, workspace, package_id)
    assert client.get(f"{detail_url}/download").status_code == 409
    assert client.get(legacy_url).status_code == 404
    assert not zip_path.exists()


def test_running_operation_publish_uses_cancel_package_lock(client, monkeypatch) -> None:
    workspace = "share-running-operation-lock"
    job_db, service, _feeder, operation, package_id = _completion_failure_setup(
        client, monkeypatch, workspace
    )
    claimed = job_db.claim_job_batch_operation()
    assert claimed["id"] == operation["id"]
    package_job = job_db.list_release_package_jobs(package_id)[0]
    service.build_operation_chunk(workspace, package_id, [str(package_job["job_id"])])
    service.complete_operation(workspace, package_id)
    assert job_db.get_workspace_package(workspace, package_id)["status"] == "ready"
    assert job_db.get_job_batch_operation(operation["id"])["status"] == "running"
    _workspace(client, TARGET_WS)
    client.app.state.materials_service.storage = client.app.state.job_artifact_objects.storage

    from server.app.services.release_package_build import ReleasePackageBuildService

    original_lock = ReleasePackageBuildService.package_lock
    lock_held = Event()

    @contextmanager
    def tracked_lock(build_service, workspace_id, package_id):
        with original_lock(build_service, workspace_id, package_id):
            lock_held.set()
            try:
                yield
            finally:
                lock_held.clear()

    monkeypatch.setattr(ReleasePackageBuildService, "package_lock", tracked_lock)
    from server.app.jobs.queries.package_shares import PackageShareQueries

    original_publish = PackageShareQueries.publish

    def checked_publish(self, *args, **kwargs):
        assert lock_held.is_set(), "publication must share the cancel package lock"
        return original_publish(self, *args, **kwargs)

    monkeypatch.setattr(PackageShareQueries, "publish", checked_publish)

    response = client.post(
        _share_url(package_id, workspace_id=workspace),
        json={"target_workspace_id": TARGET_WS, "idempotency_key": "running-operation-lock"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["share"]["status"] == "ready"
    assert job_db.get_job_batch_operation(operation["id"])["status"] == "running"
    assert not lock_held.is_set()


def test_share_before_feeder_fail_publishes_before_failure_cleanup(client, monkeypatch) -> None:
    workspace = "share-before-feeder-fail"
    job_db, service, feeder, operation, package_id = _completion_failure_setup(
        client, monkeypatch, workspace
    )
    claimed = job_db.claim_job_batch_operation()
    assert claimed["id"] == operation["id"]
    package_job = job_db.list_release_package_jobs(package_id)[0]
    service.build_operation_chunk(workspace, package_id, [str(package_job["job_id"])])
    service.complete_operation(workspace, package_id)
    _workspace(client, TARGET_WS)
    client.app.state.materials_service.storage = client.app.state.job_artifact_objects.storage

    import importlib

    feeder_module = importlib.import_module("server.app.services.job_batch_operations.feeder")
    original_fail = feeder_module.fail_package_operation
    feeder_attempted = Event()
    allow_publish = Event()
    publish_reached = Event()
    events = []

    def tracked_fail(*args):
        feeder_attempted.set()
        return original_fail(*args)

    original_status_failure = job_db.fail_job_batch_operation

    def tracked_status_failure(*args):
        result = original_status_failure(*args)
        events.append("failed")
        return result

    query_module = importlib.import_module("server.app.jobs.queries.package_shares")
    original_publish = query_module.publish_material_intents_tx

    def blocked_publish(*args, **kwargs):
        publish_reached.set()
        assert allow_publish.wait(timeout=10)
        result = original_publish(*args, **kwargs)
        events.append("share")
        return result

    monkeypatch.setattr(feeder_module, "fail_package_operation", tracked_fail)
    monkeypatch.setattr(job_db, "fail_job_batch_operation", tracked_status_failure)
    monkeypatch.setattr(query_module, "publish_material_intents_tx", blocked_publish)
    monkeypatch.setattr(job_db, "claim_job_batch_operation", lambda: operation)

    def fail_chunk(_operation):
        raise RuntimeError("injected feeder failure")

    monkeypatch.setattr(feeder, "_consume_chunk", fail_chunk)
    with ThreadPoolExecutor(max_workers=2) as pool:
        sharing = pool.submit(
            client.post,
            _share_url(package_id, workspace_id=workspace),
            json={"target_workspace_id": TARGET_WS, "idempotency_key": "share-before-fail"},
        )
        assert publish_reached.wait(timeout=10)
        failing = pool.submit(feeder.consume_once)
        assert feeder_attempted.wait(timeout=10)
        allow_publish.set()
        response = sharing.result(timeout=10)
        assert failing.result(timeout=10) is True

    assert events == ["share", "failed"]
    assert response.status_code == 200, response.text
    receipt = response.json()["share"]
    assert receipt["status"] == "ready"
    assert job_db.get_job_batch_operation(operation["id"])["status"] == "failed"
    assert job_db.get_workspace_package(workspace, package_id)["status"] == "failed"
    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from materials").fetchone()["n"] == 2
        assert conn.execute("select count(*) as n from material_bundles").fetchone()["n"] == 1
        assert conn.execute("select count(*) as n from material_provenances").fetchone()["n"] == 2
    assert client.get(f"{_share_url(package_id, workspace)}/{receipt['id']}").status_code == 200


def test_feeder_fail_before_share_rejects_without_target_rows(client, monkeypatch) -> None:
    workspace = "feeder-fail-before-share"
    job_db, service, feeder, operation, package_id = _completion_failure_setup(
        client, monkeypatch, workspace
    )
    claimed = job_db.claim_job_batch_operation()
    assert claimed["id"] == operation["id"]
    package_job = job_db.list_release_package_jobs(package_id)[0]
    service.build_operation_chunk(workspace, package_id, [str(package_job["job_id"])])
    service.complete_operation(workspace, package_id)
    _workspace(client, TARGET_WS)
    client.app.state.materials_service.storage = client.app.state.job_artifact_objects.storage
    monkeypatch.setattr(job_db, "claim_job_batch_operation", lambda: operation)

    def fail_chunk(_operation):
        raise RuntimeError("injected feeder failure")

    monkeypatch.setattr(feeder, "_consume_chunk", fail_chunk)
    assert feeder.consume_once() is True
    assert job_db.get_job_batch_operation(operation["id"])["status"] == "failed"
    assert job_db.get_workspace_package(workspace, package_id)["status"] == "failed"

    response = client.post(
        _share_url(package_id, workspace_id=workspace),
        json={"target_workspace_id": TARGET_WS, "idempotency_key": "failed-before-share"},
    )

    _assert_no_new_share_or_target(job_db, package_id, response)


def test_bound_machine_tokens_get_off_allowlist_404_for_share_reads(client) -> None:
    storage = FakeObjectStorage()
    package_id = _ready_package(client, storage)
    response = client.post(
        _share_url(package_id),
        json={"target_workspace_id": TARGET_WS, "idempotency_key": "machine-read"},
    )
    assert response.status_code == 200, response.text
    receipt = response.json()["share"]
    issued = client.post(f"/api/workspaces/{SOURCE_WS}/api-tokens", json={"label": "source"})
    assert issued.status_code == 201, issued.text
    source_api = client.__class__(client.app)
    source_api.headers["authorization"] = f"Bearer {issued.json()['api_token']}"
    assert source_api.get(f"{_share_url(package_id)}/{receipt['id']}").status_code == 404

    bundle = client.get(
        f"/api/workspaces/{TARGET_WS}/material-bundles/{receipt['bundles'][0]['id']}"
    )
    material_id = bundle.json()["bundle"]["members"][0]["material_id"]
    target_issued = client.post(f"/api/workspaces/{TARGET_WS}/api-tokens", json={"label": "target"})
    assert target_issued.status_code == 201, target_issued.text
    target_api = client.__class__(client.app)
    target_api.headers["authorization"] = f"Bearer {target_issued.json()['api_token']}"
    provenance_url = f"/api/workspaces/{TARGET_WS}/materials/{material_id}/package-share-provenance"
    assert target_api.get(provenance_url).status_code == 404


@pytest.mark.parametrize("failure_kind", ["head_missing", "head_empty", "copy_error"])
def test_copy_failures_hide_storage_keys_and_etags(client, monkeypatch, failure_kind: str) -> None:
    storage = FakeObjectStorage()
    package_id = _ready_package(client, storage)
    leaked: dict[str, str] = {}
    if failure_kind == "copy_error":

        def fail_copy(source_key, _destination_key, source_etag=""):
            leaked["source_key"] = source_key
            leaked["source_etag"] = source_etag
            raise ClientError(
                {
                    "Error": {
                        "Code": "InternalError",
                        "Message": f"raw failure {source_key} {source_etag}",
                    }
                },
                "CopyObject",
            )

        monkeypatch.setattr(storage, "copy_object", fail_copy)
    else:
        original_head = storage.head_object

        def failed_manifest_head(storage_key):
            if storage_key.endswith("/manifest.json"):
                leaked["manifest_key"] = storage_key
                if failure_kind == "head_missing":
                    return None
                return ObjectHead(size_bytes=len(storage.objects[storage_key]), etag="")
            return original_head(storage_key)

        monkeypatch.setattr(storage, "head_object", failed_manifest_head)

    response = client.post(
        _share_url(package_id),
        json={"target_workspace_id": TARGET_WS, "idempotency_key": f"leak-{failure_kind}"},
    )
    assert response.status_code == 422, response.text
    with client.app.state.job_db.read() as conn:
        row = conn.execute("select id from package_shares").fetchone()
    receipt = client.get(f"{_share_url(package_id)}/{row['id']}")
    assert receipt.status_code == 200
    assert receipt.json()["share"]["status"] == "failed"
    for public_text in (response.text, receipt.text):
        for secret in leaked.values():
            assert secret not in public_text
        assert "v2g0/m_" not in public_text
    assert not [key for key in storage.objects if key.startswith(f"{TARGET_WS}/")]


def test_package_share_auth_and_storage_degradation(anon_client, client) -> None:
    assert anon_client.post("/api/workspaces/ws/packages/1/shares", json={}).status_code == 401
    assert anon_client.get("/api/workspaces/ws/packages/1/shares/share-1").status_code == 401
    assert (
        anon_client.get("/api/workspaces/ws/materials/mat-1/package-share-provenance").status_code
        == 401
    )

    package_id = _ready_package(client, FakeObjectStorage())
    client.app.state.materials_service.storage = None
    response = client.post(
        _share_url(package_id),
        json={"target_workspace_id": TARGET_WS, "idempotency_key": "storage-off"},
    )
    assert response.status_code == 503
