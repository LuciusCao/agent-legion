from __future__ import annotations

import gzip
import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.job_packages import JobPackageService
from server.app.services.workspace_release_manifests import WorkspaceReleaseManifestsService
from server.app.storage_paths import resolve_job_dir
from tests.fakes.storage import FakeObjectStorage


def snapshot(outputs: list[str], *, second_node_same_name: bool = False) -> str:
    nodes = {
        "produce": {"node_type": "code", "label": "Produce", "outputs": outputs},
    }
    if second_node_same_name:
        nodes["other"] = {"node_type": "code", "label": "Other", "outputs": outputs}
    return json.dumps({"nodes": nodes}, separators=(",", ":"))


def create_job(
    job_db: Any,
    workspace_id: str,
    source_id: str,
    *,
    status: str = "completed",
    outputs: list[str] | None = None,
    second_node_same_name: bool = False,
    title: str | None = None,
) -> dict[str, Any]:
    if job_db.get_workspace(workspace_id) is None:
        job_db.create_workspace(workspace_id)
    names = ["result.json"] if outputs is None else outputs
    job = job_db.create_job(
        "release",
        "test",
        source_id,
        "",
        source_id if title is None else title,
        ["produce"],
        workspace_id=workspace_id,
        workflow_revision_id=f"revision-{workspace_id}",
        workflow_version=1,
        workflow_definition_hash="frozen-hash",
        workflow_definition_snapshot_json=snapshot(
            names, second_node_same_name=second_node_same_name
        ),
    )
    if status != "queued":
        job_db.update_job_status(str(job["id"]), status)
    return job_db.get_job(str(job["id"]))


def set_manifest(job_db: Any, workspace_id: str, names: list[str]) -> dict[str, Any]:
    manifests = WorkspaceReleaseManifestsService(job_db)
    current = manifests.get_current(workspace_id)
    return manifests.update(
        workspace_id,
        artifact_names=names,
        expected_revision=int(current["revision"]),
        created_by="test",
    )


def put_artifact(
    job_db: Any,
    storage: FakeObjectStorage,
    job: dict[str, Any],
    payload: bytes,
    *,
    name: str = "result.json",
    node_key: str = "produce",
    gzipped: bool = False,
    content_hash: str | None = None,
    attempt: str | None = None,
) -> dict[str, Any]:
    version = (
        attempt or uuid.uuid5(uuid.NAMESPACE_URL, f"{job['id']}:{node_key}:{name}:{payload!r}").hex
    )
    key = f"jobs/{job['workspace_id']}/{job['id']}/.v/{version}/{name}"
    stored = gzip.compress(payload) if gzipped else payload
    if gzipped:
        key += ".gz"
    storage.objects[key] = stored
    row = {
        "job_id": str(job["id"]),
        "node_key": node_key,
        "name": name,
        "storage_key": key,
        "size_bytes": len(stored),
        "content_hash": hashlib.sha256(payload).hexdigest()
        if content_hash is None
        else content_hash,
    }
    with job_db.write() as conn:
        conn.execute(
            "insert into job_artifacts(job_id, node_key, name, storage_key, size_bytes, content_hash)"
            " values (%s, %s, %s, %s, %s, %s)"
            " on conflict(job_id, node_key, name) do update set"
            " storage_key=excluded.storage_key, size_bytes=excluded.size_bytes,"
            " content_hash=excluded.content_hash, uploaded_at=current_timestamp",
            tuple(row.values()),
        )
    return row


def write_local_artifact(
    job: dict[str, Any], settings: Any, payload: bytes, *, name: str = "result.json"
) -> None:
    path = resolve_job_dir(job, settings.jobs_dir) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def make_service(job_db: Any, settings: Any, storage: FakeObjectStorage) -> JobPackageService:
    return JobPackageService(job_db, settings, object_store=JobArtifactObjectStore(job_db, storage))


def _workspace(client, workspace_id: str) -> None:
    response = client.post("/api/workspaces", json={"id": workspace_id, "name": "Release"})
    assert response.status_code == 200, response.text


def _completion_failure_setup(client, monkeypatch, workspace: str):
    _workspace(client, workspace)
    storage = FakeObjectStorage()
    client.app.state.job_artifact_objects.storage = storage
    job_db = client.app.state.job_db
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"payload")
    set_manifest(job_db, workspace, ["result.json"])
    service = make_service(job_db, client.app.state.settings, storage)
    monkeypatch.setattr(
        "server.app.services.release_package_dispatch.should_enqueue", lambda _s: True
    )
    accepted = service.package_dispatch(
        workspace,
        job_ids=[job["id"]],
        idempotency_key="completion-failure",
        created_by="user:test",
    )
    operation = accepted["operation"]
    package_id = json.loads(operation["target_spec_json"])["params"]["package_id"]
    from server.app.services.job_batch_operations import BatchOpsExecutors, JobBatchOpsFeeder

    feeder = JobBatchOpsFeeder(
        job_db,
        client.app.state.settings,
        BatchOpsExecutors(
            rerun=None,
            deletion=None,
            execution=None,
            pause=None,
            upgrade=None,
            packages=service,
            approvals=None,
        ),
    )
    return job_db, service, feeder, operation, package_id


def _package_paths(client, workspace: str, package_id: int) -> tuple[str, str, Path]:
    detail_url = f"/api/workspaces/{workspace}/packages/{package_id}"
    legacy_url = f"{detail_url.rsplit('/', 1)[0]}/release-package-{package_id}.zip"
    zip_path = (
        client.app.state.settings.packages_dir
        / f"workspace-{workspace}"
        / f"release-package-{package_id}.zip"
    )
    return detail_url, legacy_url, zip_path
