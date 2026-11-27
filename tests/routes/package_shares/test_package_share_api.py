from __future__ import annotations

import json

from tests.fakes.storage import FakeObjectStorage
from tests.routes.shared_resources.helpers import create_user
from tests.services.artifact_release.release_package_helpers import (
    create_job,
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


def _share_url(package_id: int) -> str:
    return f"/api/workspaces/{SOURCE_WS}/packages/{package_id}/shares"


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
