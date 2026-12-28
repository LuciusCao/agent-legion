from __future__ import annotations

import json

from server.app.auth import scoped_tokens
from tests.fakes.storage import FakeObjectStorage
from tests.routes.package_shares.helpers import ready_api_package as _ready_package
from tests.routes.package_shares.helpers import share_url as _share_url
from tests.routes.shared_resources.helpers import create_user
from tests.services.package_shares.helpers import SOURCE_WS, TARGET_WS


def _shared_package(client):
    package_id = _ready_package(client, FakeObjectStorage())
    response = client.post(
        _share_url(package_id),
        json={"target_workspace_id": TARGET_WS, "idempotency_key": "physical-api-share"},
    )
    assert response.status_code == 200, response.text
    return package_id


def _delete_url(package_id: int) -> str:
    return (
        f"/api/workspaces/{SOURCE_WS}/packages/{package_id}/share-targets/"
        f"{TARGET_WS}/delete-operations"
    )


def test_target_delete_requires_target_editor_and_returns_rereadable_receipt(
    client, job_db
) -> None:
    package_id = _shared_package(client)
    viewer, _ = create_user(client, "physical-target-viewer", {TARGET_WS: "viewer"})
    editor, _ = create_user(client, "physical-target-editor", {TARGET_WS: "editor"})
    outsider, _ = create_user(client, "physical-target-outsider", {SOURCE_WS: "editor"})
    body = {"expected_generation": 1, "idempotency_key": "physical-target-delete"}

    assert viewer.post(_delete_url(package_id), json=body).status_code == 403
    assert outsider.post(_delete_url(package_id), json=body).status_code == 404
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {scoped_tokens.mint_scoped_token(job_db, admin_id)}"
    assert scoped.post(_delete_url(package_id), json=body).status_code == 403

    deleted = editor.post(_delete_url(package_id), json=body)
    assert deleted.status_code == 200, deleted.text
    operation = deleted.json()["operation"]
    assert operation["kind"] == "target_delete"
    assert operation["status"] == "completed"
    assert operation["released_count"] == 2
    assert operation["pending_count"] == operation["failed_count"] == 0
    assert "storage_key" not in json.dumps(deleted.json())
    assert len(operation["releases"]) == 2
    assert all(len(release["key_hash"]) == 64 for release in operation["releases"])
    assert editor.post(_delete_url(package_id), json=body).json() == deleted.json()
    assert (
        editor.post(_delete_url(package_id), json={**body, "expected_generation": 2}).status_code
        == 409
    )

    operation_url = (
        f"/api/workspaces/{SOURCE_WS}/packages/{package_id}/"
        f"share-target-operations/{operation['id']}/physical"
    )
    fetched = editor.get(operation_url)
    assert fetched.status_code == 200
    assert fetched.json() == deleted.json()
    assert viewer.get(operation_url).status_code == 200
    assert outsider.get(operation_url).status_code == 404


def test_source_delete_returns_persistent_tombstone_receipt(client) -> None:
    package_id = _shared_package(client)
    response = client.delete(f"/api/workspaces/{SOURCE_WS}/packages/{package_id}")

    assert response.status_code == 200, response.text
    assert response.json()["deleted"] is True
    operation = response.json()["operation"]
    assert operation["kind"] == "source_tombstone"
    assert operation["status"] == "completed"
    assert operation["released_count"] == 1
    assert "storage_key" not in json.dumps(response.json())
    assert client.get(f"/api/workspaces/{SOURCE_WS}/packages").json()["packages"] == []

    operation_url = (
        f"/api/workspaces/{SOURCE_WS}/packages/{package_id}/lifecycle-operations/{operation['id']}"
    )
    fetched = client.get(operation_url)
    assert fetched.status_code == 200
    assert fetched.json()["operation"] == operation
    replay = client.delete(f"/api/workspaces/{SOURCE_WS}/packages/{package_id}")
    assert replay.status_code == 200
    assert replay.json() == response.json()
