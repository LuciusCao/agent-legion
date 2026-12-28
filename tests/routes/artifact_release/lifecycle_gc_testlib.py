from __future__ import annotations

from datetime import UTC, datetime, timedelta

from server.app.services import s3_jobs_gc
from server.app.services.s3_gc_runner import run_gc
from tests.fakes.storage import FakeObjectStorage


def _workspace(client, workspace_id: str) -> None:
    response = client.post("/api/workspaces", json={"id": workspace_id, "name": "Release"})
    assert response.status_code == 200, response.text


def _member(client, workspace_id: str, username: str, role: str | None):
    response = client.post("/api/users", json={"username": username, "password": "pw1"})
    assert response.status_code == 201, response.text
    user_id = response.json()["id"]
    if role is not None:
        response = client.put(
            f"/api/workspaces/{workspace_id}/members",
            json={"user_id": user_id, "role": role},
        )
        assert response.status_code == 200, response.text
    member = client.__class__(client.app)
    response = member.post("/api/auth/login", json={"username": username, "password": "pw1"})
    assert response.status_code == 200, response.text
    member.headers["x-agent-legion-request"] = "1"
    return member


class LifecycleBatchStorage(FakeObjectStorage):
    def delete_objects(self, Bucket: str, Delete: dict) -> dict:
        for item in Delete["Objects"]:
            self.delete_object(item["Key"])
        return {"Errors": []}


def collect_with_bounded_gc(job_db, storage: LifecycleBatchStorage, storage_keys: list[str]):
    entries = [
        s3_jobs_gc.ObjectEntry(
            key=key,
            last_modified=datetime.now(UTC) - timedelta(hours=72),
            size_bytes=1,
        )
        for key in storage_keys
    ]

    def lister(prefix: str):
        yield from (entry for entry in entries if entry.key.startswith(prefix))

    return run_gc(
        lister,
        job_db.scan_object_storage_keys,
        apply=True,
        client=storage,
        bucket="bucket",
        revalidate=job_db.existing_object_storage_keys,
        revalidate_tx=job_db.existing_object_storage_keys_tx,
        authority_guard=job_db.authority_delete_guard,
    )
