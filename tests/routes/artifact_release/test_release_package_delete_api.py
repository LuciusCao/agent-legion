from __future__ import annotations

import io
import zipfile

from tests.routes.artifact_release.lifecycle_gc_testlib import (
    LifecycleBatchStorage,
    _member,
    _workspace,
    collect_with_bounded_gc,
)
from tests.services.artifact_release.release_package_helpers import (
    create_job,
    put_artifact,
    set_manifest,
)


def test_release_package_by_id_api_permissions_lock_delete_and_legacy(client_factory) -> None:
    with client_factory(fresh=True) as client:
        workspace = "release-api-packages"
        _workspace(client, workspace)
        storage = LifecycleBatchStorage()
        client.app.state.job_artifact_objects.storage = storage
        job_db = client.app.state.job_db
        job = create_job(job_db, workspace, "job")
        put_artifact(job_db, storage, job, b"published")
        manifest = set_manifest(job_db, workspace, ["result.json"])
        viewer = _member(client, workspace, "release-package-viewer", "viewer")
        outsider = _member(client, workspace, "release-package-outsider", None)

        response = client.post(
            f"/api/workspaces/{workspace}/jobs/package",
            json={
                "job_ids": [job["id"]],
                "idempotency_key": "api-create",
                "expected_release_manifest_revision": manifest["revision"],
                "expected_release_manifest_hash": manifest["manifest_hash"],
            },
        )
        assert response.status_code == 200, response.text
        created = response.json()
        package_id = created["package_id"]
        assert created["package_status"] == "ready"
        assert created["package_manifest_hash"]

        detail_url = f"/api/workspaces/{workspace}/packages/{package_id}"
        detail = viewer.get(detail_url)
        assert detail.status_code == 200, detail.text
        assert detail.json()["release_manifest_revision"] == manifest["revision"]
        assert detail.json()["release_manifest_hash"] == manifest["manifest_hash"]
        assert detail.json()["shareable"] is True
        assert outsider.get(detail_url).status_code == 404
        jobs = viewer.get(f"{detail_url}/jobs?limit=1")
        assert jobs.status_code == 200
        assert jobs.json()["jobs"][0]["status"] == "succeeded"
        assert jobs.json()["jobs"][0]["workflow_revision_id"] == job["workflow_revision_id"]
        assert jobs.json()["jobs"][0]["workflow_definition_hash"] == "frozen-hash"
        assert jobs.json()["next_cursor"] is None
        items = viewer.get(f"{detail_url}/items?limit=1")
        assert items.status_code == 200
        item = items.json()["items"][0]
        assert item["job_id"] == job["id"]
        assert item["workflow_revision_id"] == job["workflow_revision_id"]
        assert item["artifact_version"]
        assert item["content_hash"]
        assert item["size_bytes"] == len(b"published")

        download = viewer.get(f"{detail_url}/download")
        assert download.status_code == 200, download.text
        with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
            assert archive.read(item["entry_path"]) == b"published"
        assert (
            viewer.post(
                f"/api/workspaces/{workspace}/jobs/package", json={"job_ids": [job["id"]]}
            ).status_code
            == 403
        )
        assert viewer.post(f"{detail_url}/retry", json={}).status_code == 403
        assert viewer.delete(detail_url).status_code == 403

        assert client.patch(detail_url, json={"locked": True}).status_code == 200
        assert client.delete(detail_url).status_code == 400
        assert client.patch(detail_url, json={"locked": False}).status_code == 200
        raw_keys = [row["storage_key"] for row in job_db.list_release_package_items(package_id)]
        storage.deleted.clear()
        deleted = client.delete(detail_url)
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted"] is True
        operation = deleted.json()["operation"]
        assert operation["kind"] == "source_tombstone"
        assert operation["status"] == "completed"
        assert operation["released_count"] == len(raw_keys)
        assert operation["pending_count"] == operation["failed_count"] == 0
        with job_db.read() as conn:
            package = conn.execute(
                "select tombstoned_at from workspace_packages where id=%s", (package_id,)
            ).fetchone()
            items = conn.execute(
                "select storage_key, object_released_at from release_package_items"
                " where package_id=%s",
                (package_id,),
            ).fetchall()
            releases = conn.execute(
                "select status from package_lifecycle_object_releases where operation_id=%s",
                (operation["id"],),
            ).fetchall()
        assert package["tombstoned_at"] is not None
        assert {row["storage_key"] for row in items} == set(raw_keys)
        assert all(row["object_released_at"] is not None for row in items)
        assert [row["status"] for row in releases] == ["released"] * len(raw_keys)
        assert storage.deleted == []
        assert all(key in storage.objects for key in raw_keys)
        assert client.get(detail_url).status_code == 404
        receipt = client.get(f"{detail_url}/lifecycle-operations/{operation['id']}")
        assert receipt.status_code == 200, receipt.text
        assert receipt.json()["operation"] == operation
        assert job_db.existing_object_storage_keys(raw_keys) == set()

        gc_result = collect_with_bounded_gc(job_db, storage, raw_keys)
        assert gc_result.stat("release_package", "deleted", phase="apply").objects == len(raw_keys)
        assert set(storage.deleted) == set(raw_keys)
        assert all(key not in storage.objects for key in raw_keys)

        legacy_path = client.app.state.settings.packages_dir / f"workspace-{workspace}" / "old.zip"
        legacy_path.parent.mkdir(parents=True, exist_ok=True)
        legacy_path.write_bytes(b"legacy-zip")
        legacy_id = job_db.insert_workspace_package(
            workspace,
            f"packages/workspace-{workspace}/old.zip",
            name="Legacy",
            job_count=1,
            size_bytes=10,
        )
        legacy_url = f"/api/workspaces/{workspace}/packages/{legacy_id}"
        legacy = client.get(legacy_url)
        assert legacy.status_code == 200
        assert legacy.json()["status"] == "legacy"
        assert legacy.json()["shareable"] is False
        assert legacy.json()["release_manifest_revision"] is None
        assert client.get(f"{legacy_url}/jobs").json() == {"jobs": [], "next_cursor": None}
        assert client.get(f"{legacy_url}/items").json() == {"items": [], "next_cursor": None}
        assert client.post(f"{legacy_url}/retry", json={}).status_code == 404
        assert client.get(f"{legacy_url}/download").content == b"legacy-zip"
