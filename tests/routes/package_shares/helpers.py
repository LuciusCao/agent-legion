from __future__ import annotations

from tests.fakes.storage import FakeObjectStorage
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


def ready_api_package(client, storage: FakeObjectStorage) -> int:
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


def share_url(package_id: int, workspace_id: str = SOURCE_WS) -> str:
    return f"/api/workspaces/{workspace_id}/packages/{package_id}/shares"
