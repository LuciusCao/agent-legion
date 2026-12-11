from __future__ import annotations

import hashlib
import io
import json
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest

from server.app.jobs.queries.workspace_release_manifests import release_manifest_hash
from tests.fakes.storage import FakeObjectStorage
from tests.services.artifact_release.release_package_helpers import (
    _completion_failure_setup,
    _package_paths,
    create_job,
    make_service,
    put_artifact,
    set_manifest,
)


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


def test_release_package_by_id_api_permissions_lock_delete_and_legacy(client_factory) -> None:
    with client_factory(fresh=True) as client:
        workspace = "release-api-packages"
        _workspace(client, workspace)
        storage = FakeObjectStorage()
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
        assert client.delete(detail_url).status_code == 200
        assert client.get(detail_url).status_code == 404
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


def test_release_package_retry_is_new_immutable_package_and_idempotent(client_factory) -> None:
    with client_factory(fresh=True) as client:
        workspace = "release-api-retry"
        _workspace(client, workspace)
        client.app.state.job_artifact_objects.storage = FakeObjectStorage()
        job_db = client.app.state.job_db
        job = create_job(job_db, workspace, "missing")
        set_manifest(job_db, workspace, ["result.json"])

        original = client.post(
            f"/api/workspaces/{workspace}/jobs/package",
            json={"job_ids": [job["id"]], "idempotency_key": "original"},
        )
        assert original.status_code == 200, original.text
        assert original.json()["package_status"] == "failed"
        original_id = original.json()["package_id"]
        retry_url = f"/api/workspaces/{workspace}/packages/{original_id}/retry"
        retry = client.post(retry_url, json={"idempotency_key": "retry-1"})
        assert retry.status_code == 200, retry.text
        assert retry.json()["package_status"] == "failed"
        assert retry.json()["package_id"] != original_id
        replay = client.post(retry_url, json={"idempotency_key": "retry-1"})
        assert replay.status_code == 200, replay.text
        assert replay.json()["package_id"] == retry.json()["package_id"]
        detail = client.get(
            f"/api/workspaces/{workspace}/packages/{retry.json()['package_id']}"
        ).json()
        assert detail["retry_of_package_id"] == original_id
        conflict = client.post(retry_url, json={"idempotency_key": "retry-1", "unexpected": 1})
        assert conflict.status_code == 422


@pytest.mark.parametrize("optional", [False, True], ids=["required-only", "with-optional"])
def test_release_package_manifest_conflict_is_json_without_internal_optional(
    client_factory, optional: bool
) -> None:
    with client_factory(fresh=True) as client:
        workspace = "release-conflict-optional" if optional else "release-conflict-required"
        _workspace(client, workspace)
        client.app.state.job_artifact_objects.storage = FakeObjectStorage()
        job_db = client.app.state.job_db
        job = create_job(job_db, workspace, "job", outputs=["output.json"])
        names = ["output.json", "result.json"]
        if optional:
            document = json.dumps(names, separators=(",", ":"))
            manifest = {
                "revision": 1,
                "artifact_names": names,
                "manifest_hash": release_manifest_hash(names),
            }
            with job_db.write() as conn:
                conn.execute(
                    "insert into workspace_release_manifests("
                    "id, workspace_id, revision, artifact_names_json,"
                    " optional_artifact_names_json, manifest_hash, created_by) values ("
                    "'backfilled', %s, 1, %s, '[\"result.json\"]', %s, 'schema-v108-backfill')",
                    (workspace, document, manifest["manifest_hash"]),
                )
        else:
            manifest = set_manifest(job_db, workspace, names)

        response = client.post(
            f"/api/workspaces/{workspace}/jobs/package",
            json={
                "job_ids": [job["id"]],
                "idempotency_key": "stale-manifest",
                "expected_release_manifest_revision": 0,
                "expected_release_manifest_hash": manifest["manifest_hash"],
            },
        )

        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert detail["message"] == "Release manifest revision conflict"
        current = detail["current_manifest"]
        assert current["revision"] == manifest["revision"]
        assert current["artifact_names"] == names
        assert current["manifest_hash"] == manifest["manifest_hash"]
        assert set(current) == {"id", "revision", "artifact_names", "manifest_hash"}


def test_release_package_api_requires_authentication(anon_client) -> None:
    assert anon_client.get("/api/workspaces/ws/packages/1").status_code == 401
    assert anon_client.get("/api/workspaces/ws/packages/1/jobs").status_code == 401
    assert anon_client.get("/api/workspaces/ws/packages/1/items").status_code == 401
    assert anon_client.get("/api/workspaces/ws/packages/1/download").status_code == 401
    assert anon_client.post("/api/workspaces/ws/packages/1/retry", json={}).status_code == 401


def test_immutable_zip_name_is_never_served_by_legacy_filename_route(client_factory) -> None:
    with client_factory(fresh=True) as client:
        workspace = "release-legacy-channel"
        _workspace(client, workspace)
        storage = FakeObjectStorage()
        client.app.state.job_artifact_objects.storage = storage
        job_db = client.app.state.job_db
        job = create_job(job_db, workspace, "job")
        put_artifact(job_db, storage, job, b"payload")
        set_manifest(job_db, workspace, ["result.json"])
        created = client.post(
            f"/api/workspaces/{workspace}/jobs/package", json={"job_ids": [job["id"]]}
        )
        assert created.status_code == 200, created.text
        package_id = created.json()["package_id"]
        legacy_url = f"/api/workspaces/{workspace}/packages/release-package-{package_id}.zip"
        zip_path = (
            client.app.state.settings.packages_dir
            / f"workspace-{workspace}"
            / f"release-package-{package_id}.zip"
        )

        for status in ("building", "failed", "cancelled"):
            with job_db.write() as conn:
                conn.execute(
                    "update workspace_packages set status=%s where id=%s",
                    (status, package_id),
                )
            zip_path.write_bytes(b"must-not-be-served")
            response = client.get(legacy_url)
            assert response.status_code == 404, (status, response.text)

        with job_db.write() as conn:
            conn.execute("update workspace_packages set status='ready' where id=%s", (package_id,))
        assert client.get(legacy_url).status_code == 404
        assert (
            client.get(f"/api/workspaces/{workspace}/packages/{package_id}/download").status_code
            == 200
        )


def test_concurrent_http_rebuild_returns_two_complete_identical_responses(
    client_factory, monkeypatch
) -> None:
    with client_factory(fresh=True) as client:
        workspace = "release-http-rebuild"
        _workspace(client, workspace)
        storage = FakeObjectStorage()
        client.app.state.job_artifact_objects.storage = storage
        job_db = client.app.state.job_db
        job = create_job(job_db, workspace, "job")
        put_artifact(job_db, storage, job, b"payload")
        set_manifest(job_db, workspace, ["result.json"])
        created = client.post(
            f"/api/workspaces/{workspace}/jobs/package", json={"job_ids": [job["id"]]}
        )
        assert created.status_code == 200, created.text
        package_id = created.json()["package_id"]
        with job_db.write() as conn:
            conn.execute("update workspace_packages set path='' where id=%s", (package_id,))

        barrier = threading.Barrier(2)
        url = f"/api/workspaces/{workspace}/packages/{package_id}/download"

        def request(_index):
            barrier.wait(timeout=10)
            return client.get(url)

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(request, range(2)))
        assert [response.status_code for response in responses] == [200, 200]
        assert responses[0].content == responses[1].content
        assert (
            hashlib.sha256(responses[0].content).hexdigest()
            == hashlib.sha256(responses[1].content).hexdigest()
        )
        final_path = (
            client.app.state.settings.packages_dir
            / f"workspace-{workspace}"
            / f"release-package-{package_id}.zip"
        )
        assert responses[0].content == final_path.read_bytes()
        with zipfile.ZipFile(io.BytesIO(responses[0].content)) as archive:
            assert archive.testzip() is None
            entry_path = job_db.list_release_package_items(package_id)[0]["entry_path"]
            assert archive.read(entry_path) == b"payload"


def test_post_replace_http_failure_preserves_success_response_and_lifecycle_cleanup(
    client_factory, monkeypatch
) -> None:
    with client_factory(fresh=True) as client:
        workspace = "release-http-post-replace"
        _workspace(client, workspace)
        storage = FakeObjectStorage()
        client.app.state.job_artifact_objects.storage = storage
        job_db = client.app.state.job_db
        job = create_job(job_db, workspace, "job")
        put_artifact(job_db, storage, job, b"payload")
        set_manifest(job_db, workspace, ["result.json"])
        created = client.post(
            f"/api/workspaces/{workspace}/jobs/package", json={"job_ids": [job["id"]]}
        )
        assert created.status_code == 200, created.text
        package_id = created.json()["package_id"]
        with job_db.write() as conn:
            conn.execute("update workspace_packages set path='' where id=%s", (package_id,))

        from server.app.services.release_package_build import ReleasePackageBuildService

        original_package = ReleasePackageBuildService._package
        calls: dict[str, int] = {}

        def flaky_package(self, workspace_id, requested_id):
            calls["total"] = calls.get("total", 0) + 1
            if calls["total"] == 3:
                raise RuntimeError("injected post-replace DB failure")
            return original_package(self, workspace_id, requested_id)

        monkeypatch.setattr(ReleasePackageBuildService, "_package", flaky_package)
        url = f"/api/workspaces/{workspace}/packages/{package_id}/download"

        def request(name):
            threading.current_thread().name = name
            try:
                return client.get(url)
            except RuntimeError as exc:
                return exc

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(request, ("A", "B")))
        assert sum(isinstance(outcome, RuntimeError) for outcome in outcomes) == 1
        success = next(outcome for outcome in outcomes if not isinstance(outcome, RuntimeError))
        assert success.status_code == 200, success.text
        final_path = (
            client.app.state.settings.packages_dir
            / f"workspace-{workspace}"
            / f"release-package-{package_id}.zip"
        )
        assert final_path.exists()
        assert success.content == final_path.read_bytes()
        assert (
            hashlib.sha256(success.content).hexdigest()
            == hashlib.sha256(final_path.read_bytes()).hexdigest()
        )
        with zipfile.ZipFile(io.BytesIO(success.content)) as archive:
            assert archive.testzip() is None

        with job_db.write() as conn:
            conn.execute(
                "update workspace_packages set status='building' where id=%s",
                (package_id,),
            )
        from tests.services.artifact_release.release_package_helpers import make_service

        make_service(job_db, client.app.state.settings, storage).fail_operation(
            workspace, package_id, "terminal failure"
        )
        assert not final_path.exists()
        legacy_url = f"/api/workspaces/{workspace}/packages/release-package-{package_id}.zip"
        assert client.get(legacy_url).status_code == 404
        assert client.get(url).status_code == 409


def test_http_delete_waits_for_rebuild_and_final_zip_never_resurrects(
    client_factory, monkeypatch
) -> None:
    with client_factory(fresh=True) as client:
        workspace = "release-http-delete-rebuild"
        _workspace(client, workspace)
        storage = FakeObjectStorage()
        client.app.state.job_artifact_objects.storage = storage
        job_db = client.app.state.job_db
        job = create_job(job_db, workspace, "job")
        put_artifact(job_db, storage, job, b"payload")
        set_manifest(job_db, workspace, ["result.json"])
        created = client.post(
            f"/api/workspaces/{workspace}/jobs/package", json={"job_ids": [job["id"]]}
        )
        assert created.status_code == 200, created.text
        package_id = created.json()["package_id"]
        with job_db.write() as conn:
            conn.execute("update workspace_packages set path='' where id=%s", (package_id,))

        from server.app.services.release_package_objects import ReleasePackageObjectService

        original_write = ReleasePackageObjectService.write_zip
        original_delete = job_db.delete_workspace_package
        write_started = threading.Event()
        allow_write = threading.Event()
        delete_called = threading.Event()

        def blocked_write(self, *args, **kwargs):
            write_started.set()
            assert allow_write.wait(timeout=10)
            return original_write(self, *args, **kwargs)

        def marked_delete(*args, **kwargs):
            delete_called.set()
            return original_delete(*args, **kwargs)

        monkeypatch.setattr(ReleasePackageObjectService, "write_zip", blocked_write)
        monkeypatch.setattr(job_db, "delete_workspace_package", marked_delete)
        download_url = f"/api/workspaces/{workspace}/packages/{package_id}/download"
        delete_url = f"/api/workspaces/{workspace}/packages/{package_id}"
        with ThreadPoolExecutor(max_workers=2) as pool:
            download = pool.submit(client.get, download_url)
            assert write_started.wait(timeout=10)
            deletion = pool.submit(client.delete, delete_url)
            assert not delete_called.is_set()
            allow_write.set()
            response = download.result(timeout=20)
            deleted = deletion.result(timeout=20)
        assert response.status_code == 200, response.text
        assert deleted.status_code == 200, deleted.text
        final_path = (
            client.app.state.settings.packages_dir
            / f"workspace-{workspace}"
            / f"release-package-{package_id}.zip"
        )
        assert not final_path.exists()
        assert job_db.get_workspace_package(workspace, package_id) is None
        legacy_url = f"/api/workspaces/{workspace}/packages/release-package-{package_id}.zip"
        assert client.get(legacy_url).status_code == 404
        assert client.get(download_url).status_code == 404


@pytest.mark.parametrize("terminal_status", ["cancelled", "failed"])
def test_interrupted_finalize_operation_terminal_reconcile_cleans_zip_idempotently(
    client_factory, monkeypatch, terminal_status: str
) -> None:
    with client_factory(fresh=True) as client:
        workspace = f"release-reconcile-{terminal_status}"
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
            idempotency_key=f"reconcile-{terminal_status}",
            created_by="user:test",
        )
        operation = accepted["operation"]
        package_id = json.loads(operation["target_spec_json"])["params"]["package_id"]
        service.build_operation_chunk(workspace, package_id, [job["id"]])

        def interrupt_finalize(*_args, **_kwargs):
            raise KeyboardInterrupt()

        monkeypatch.setattr(job_db, "finalize_release_package", interrupt_finalize)
        with pytest.raises(KeyboardInterrupt):
            service.complete_operation(workspace, package_id)
        final_path = (
            client.app.state.settings.packages_dir
            / f"workspace-{workspace}"
            / f"release-package-{package_id}.zip"
        )
        assert final_path.exists()
        assert job_db.get_workspace_package(workspace, package_id)["status"] == "building"
        job_db.transition_job_batch_operation(
            str(operation["id"]), from_statuses=("pending",), to_status=terminal_status
        )

        detail_url = f"/api/workspaces/{workspace}/packages/{package_id}"
        first = client.get(detail_url)
        assert first.status_code == 200, first.text
        assert first.json()["status"] == terminal_status
        assert not final_path.exists()
        second = client.get(detail_url)
        assert second.json() == first.json()
        listed = client.get(f"/api/workspaces/{workspace}/packages")
        listed_again = client.get(f"/api/workspaces/{workspace}/packages")
        assert listed.status_code == listed_again.status_code == 200
        assert listed.json() == listed_again.json()
        raw_listed = service.list_workspace_packages(workspace)
        assert raw_listed == service.list_workspace_packages(workspace)
        package = raw_listed[0]
        assert package["status"] == terminal_status
        assert package["finished_at"] == first.json()["finished_at"]
        assert client.get(f"{detail_url}/download").status_code == 409
        legacy_url = f"/api/workspaces/{workspace}/packages/release-package-{package_id}.zip"
        assert client.get(legacy_url).status_code == 404


def test_post_finalize_cancel_blocks_http_download_and_never_resurrects(
    client_factory, monkeypatch
) -> None:
    with client_factory(fresh=True) as client:
        workspace = "release-post-finalize-cancel"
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
            idempotency_key="post-finalize-cancel",
            created_by="user:test",
        )
        operation = accepted["operation"]
        package_id = json.loads(operation["target_spec_json"])["params"]["package_id"]
        original_advance = job_db.advance_job_batch_operation

        from server.app.services.job_batch_operations.control import cancel_job_batch_operation

        def cancel_before_advance(op_id, **kwargs):
            assert kwargs["output"]["package_filename"].endswith(".zip")
            cancel_job_batch_operation(job_db, workspace, op_id)
            return original_advance(op_id, **kwargs)

        monkeypatch.setattr(job_db, "advance_job_batch_operation", cancel_before_advance)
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
        assert feeder.consume_once() is True
        cancelled = job_db.get_job_batch_operation(operation["id"])
        assert cancelled["status"] == "cancelled"
        assert json.loads(cancelled["output_json"]) == {}
        detail_url = f"/api/workspaces/{workspace}/packages/{package_id}"
        detail = client.get(detail_url)
        assert detail.status_code == 200
        assert detail.json()["status"] == "cancelled"
        assert detail.json()["shareable"] is False
        assert client.get(f"{detail_url}/download").status_code == 409
        legacy_url = f"/api/workspaces/{workspace}/packages/release-package-{package_id}.zip"
        assert client.get(legacy_url).status_code == 404
        final_path = (
            client.app.state.settings.packages_dir
            / f"workspace-{workspace}"
            / f"release-package-{package_id}.zip"
        )
        assert not final_path.exists()
        cancel_url = f"/api/workspaces/{workspace}/job-batch-operations/{operation['id']}/cancel"
        assert client.post(cancel_url).status_code == 409
        assert not final_path.exists()


def test_http_pre_finalize_cancel_is_cancelled_not_failed(client_factory, monkeypatch) -> None:
    with client_factory(fresh=True) as client:
        workspace = "release-pre-finalize-cancel"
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
            idempotency_key="pre-finalize-cancel",
            created_by="user:test",
        )
        operation = accepted["operation"]
        package_id = json.loads(operation["target_spec_json"])["params"]["package_id"]
        cancel_url = f"/api/workspaces/{workspace}/job-batch-operations/{operation['id']}/cancel"
        response = client.post(cancel_url)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "cancelled"
        assert response.json()["output"] == {}
        detail = client.get(f"/api/workspaces/{workspace}/packages/{package_id}")
        assert detail.json()["status"] == "cancelled"
        assert detail.json()["shareable"] is False
        assert (
            client.get(f"/api/workspaces/{workspace}/packages/{package_id}/download").status_code
            == 409
        )


@pytest.mark.parametrize("failure_stage", ["result_count", "advance_before_commit"])
def test_post_finalize_failure_revokes_ready_output_and_downloads(
    client_factory, monkeypatch, failure_stage: str
) -> None:
    with client_factory(fresh=True) as client:
        workspace = f"release-{failure_stage}"
        job_db, _service, feeder, operation, package_id = _completion_failure_setup(
            client, monkeypatch, workspace
        )
        if failure_stage == "result_count":

            def fail_count(_op_id):
                assert job_db.get_workspace_package(workspace, package_id)["status"] == "ready"
                raise RuntimeError("result count failed")

            monkeypatch.setattr(job_db, "count_job_batch_operation_results", fail_count)
        else:

            def fail_advance(_op_id, **kwargs):
                assert kwargs["output"]["package_filename"].endswith(".zip")
                assert job_db.get_workspace_package(workspace, package_id)["status"] == "ready"
                raise RuntimeError("advance failed before commit")

            monkeypatch.setattr(job_db, "advance_job_batch_operation", fail_advance)

        assert feeder.consume_once() is True

        failed = job_db.get_job_batch_operation(operation["id"])
        assert failed["status"] == "failed"
        assert json.loads(failed["output_json"]) == {}
        package = job_db.get_workspace_package(workspace, package_id)
        assert package["status"] == "failed" and package["path"] == ""
        detail_url, legacy_url, zip_path = _package_paths(client, workspace, package_id)
        for _ in range(2):
            detail = client.get(detail_url)
            assert detail.status_code == 200, detail.text
            assert detail.json()["status"] == "failed"
            assert detail.json()["shareable"] is False
            assert detail.json()["download_url"] is None
            assert client.get(f"{detail_url}/download").status_code == 409
            assert client.get(legacy_url).status_code == 404
            assert not zip_path.exists()
        cancel_url = f"/api/workspaces/{workspace}/job-batch-operations/{operation['id']}/cancel"
        assert client.post(cancel_url).status_code == 409
        assert not zip_path.exists()


@pytest.mark.parametrize("cache_hit", [True, False])
def test_advance_commit_with_uncertain_result_preserves_completed_output_and_replay(
    client_factory, monkeypatch, cache_hit: bool
) -> None:
    with client_factory(fresh=True) as client:
        workspace = f"release-advance-after-commit-{'hit' if cache_hit else 'miss'}"
        job_db, service, feeder, operation, package_id = _completion_failure_setup(
            client, monkeypatch, workspace
        )
        original_advance = job_db.advance_job_batch_operation
        original_complete = service.complete_operation
        complete_calls = 0

        def counting_complete(*args, **kwargs):
            nonlocal complete_calls
            complete_calls += 1
            return original_complete(*args, **kwargs)

        def advance_then_lose_result(op_id, **kwargs):
            advanced = original_advance(op_id, **kwargs)
            assert advanced["status"] == "completed"
            raise RuntimeError("advance committed but its result was lost")

        monkeypatch.setattr(service, "complete_operation", counting_complete)
        monkeypatch.setattr(job_db, "advance_job_batch_operation", advance_then_lose_result)
        assert feeder.consume_once() is True

        completed = job_db.get_job_batch_operation(operation["id"])
        assert completed["status"] == "completed"
        output = json.loads(completed["output_json"])
        assert output["package_filename"].endswith(".zip")
        assert job_db.get_workspace_package(workspace, package_id)["status"] == "ready"
        detail_url, legacy_url, zip_path = _package_paths(client, workspace, package_id)
        if cache_hit:
            assert zip_path.exists()
        else:
            zip_path.unlink()
        assert client.get(f"{detail_url}/download").status_code == 200
        assert zip_path.exists()
        detail = client.get(detail_url)
        assert detail.json()["status"] == "ready"
        assert detail.json()["shareable"] is True
        assert client.get(legacy_url).status_code == 404

        monkeypatch.setattr(job_db, "advance_job_batch_operation", original_advance)
        assert feeder._consume_chunk(completed) is True
        assert complete_calls == 1
        assert json.loads(job_db.get_job_batch_operation(operation["id"])["output_json"]) == output
        cancel_url = f"/api/workspaces/{workspace}/job-batch-operations/{operation['id']}/cancel"
        assert client.post(cancel_url).status_code == 409
        assert client.get(f"{detail_url}/download").status_code == 200
        assert zip_path.exists()


@pytest.mark.parametrize("first_access", ["detail", "download_hit", "download_miss"])
def test_download_and_records_reconcile_ready_package_left_by_pre_cleanup_crash(
    client_factory, monkeypatch, first_access: str
) -> None:
    with client_factory(fresh=True) as client:
        workspace = f"release-pre-cleanup-crash-{first_access}"
        job_db, _service, feeder, operation, package_id = _completion_failure_setup(
            client, monkeypatch, workspace
        )

        def fail_advance(_op_id, **_kwargs):
            raise RuntimeError("advance failed before commit")

        monkeypatch.setattr(job_db, "advance_job_batch_operation", fail_advance)

        def fail_without_cleanup(_executors, failed_operation, message):
            job_db.fail_job_batch_operation(str(failed_operation["id"]), message[:1000])

        monkeypatch.setattr(
            "server.app.services.job_batch_operations.feeder.fail_package_operation",
            fail_without_cleanup,
        )
        assert feeder.consume_once() is True
        assert job_db.get_job_batch_operation(operation["id"])["status"] == "failed"
        assert job_db.get_workspace_package(workspace, package_id)["status"] == "ready"
        detail_url, legacy_url, zip_path = _package_paths(client, workspace, package_id)
        assert zip_path.exists()

        if first_access == "download_miss":
            zip_path.unlink()
        if first_access != "detail":
            assert client.get(f"{detail_url}/download").status_code == 409
            assert not zip_path.exists()
        first = client.get(detail_url)
        assert first.json()["status"] == "failed"
        assert first.json()["shareable"] is False
        assert json.loads(job_db.get_job_batch_operation(operation["id"])["output_json"]) == {}
        assert client.get(detail_url).json() == first.json()
        assert client.get(f"{detail_url}/download").status_code == 409
        assert client.get(legacy_url).status_code == 404
        assert not zip_path.exists()
