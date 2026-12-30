from __future__ import annotations

import asyncio
import hashlib
import json
import zipfile
from contextlib import nullcontext

import pytest

from server.app.services import release_package_operation_completion as completion
from server.app.services.job_batch_operations import (
    BatchOpsExecutors,
    JobBatchOpsFeeder,
    submit_operation,
)
from server.app.services.job_batch_operations.retry import submit_retry_failed
from server.app.services.release_package_objects import ReleasePackageZipJobError
from server.app.services.workspace_package_lifecycle import WorkspacePackageNotReadyError
from tests.fakes.storage import FakeObjectStorage
from tests.services.artifact_release.release_package_helpers import (
    create_job,
    make_service,
    put_artifact,
    set_manifest,
    snapshot,
)


def _feeder(job_db, settings, service) -> JobBatchOpsFeeder:
    executors = BatchOpsExecutors(
        rerun=None,
        deletion=None,
        execution=None,
        pause=None,
        upgrade=None,
        packages=service,
        approvals=None,
    )
    return JobBatchOpsFeeder(job_db, settings, executors)


def _drain(feeder: JobBatchOpsFeeder) -> None:
    while feeder.consume_once():
        pass


def _public_items(job_db, package_id: int) -> list[dict]:
    fields = (
        "job_id",
        "workflow_revision_id",
        "node_key",
        "artifact_name",
        "artifact_version",
        "entry_path",
        "content_hash",
        "size_bytes",
        "status",
    )
    return [
        {field: item[field] for field in fields}
        for item in job_db.list_release_package_items(package_id)
    ]


def test_sync_async_share_frozen_selection_and_retry_creates_new_package(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-async"
    good = create_job(job_db, workspace, "good")
    missing = create_job(job_db, workspace, "missing")
    old = put_artifact(job_db, storage, good, b"old", attempt="a" * 32)
    manifest = set_manifest(job_db, workspace, ["result.json"])

    sync = service.package(workspace, [good["id"], missing["id"]], idempotency_key="sync")
    monkeypatch.setattr(
        "server.app.services.release_package_dispatch.should_enqueue", lambda _size: True
    )
    accepted = service.package_dispatch(
        workspace,
        job_ids=[good["id"], missing["id"]],
        expected_manifest_revision=manifest["revision"],
        expected_manifest_hash=manifest["manifest_hash"],
        idempotency_key="async",
        created_by="user:test",
    )
    operation = accepted["operation"]
    assert operation["status"] == "pending"
    package_id = json.loads(operation["target_spec_json"])["params"]["package_id"]

    set_manifest(job_db, workspace, ["new-live-only.json"])
    put_artifact(job_db, storage, good, b"new", attempt="b" * 32)
    _drain(_feeder(job_db, settings, service))

    completed = job_db.get_job_batch_operation(operation["id"])
    assert completed["status"] == "completed"
    assert (completed["succeeded_count"], completed["failed_count"]) == (1, 1)
    async_package = job_db.get_workspace_package(workspace, package_id)
    assert async_package["status"] == "ready_with_failures"
    assert async_package["release_manifest_revision"] == manifest["revision"]
    assert async_package["release_manifest_hash"] == manifest["manifest_hash"]
    assert _public_items(job_db, package_id) == _public_items(job_db, sync["package_id"])
    item = job_db.list_release_package_items(package_id)[0]
    assert item["artifact_version"] == "a" * 32
    assert item["source_storage_key"] == old["storage_key"]
    assert storage.objects[item["storage_key"]] == b"old"

    puts = storage.put_calls
    with job_db.write() as conn:
        conn.execute(
            "update job_batch_operations set next_index=0, status='running',"
            " updated_at=current_timestamp - interval '1 hour' where id=%s",
            (operation["id"],),
        )
    _drain(_feeder(job_db, settings, service))
    assert storage.put_calls == puts
    assert len(job_db.list_workspace_packages(workspace)) == 2

    retry = submit_retry_failed(job_db, workspace, str(operation["id"]), created_by="user:retry")
    _drain(_feeder(job_db, settings, service))
    retry_spec = json.loads(retry["target_spec_json"])
    retry_id = retry_spec["params"]["retry_of_package_id"]
    assert retry_id == package_id
    new_package = job_db.get_release_package_by_idempotency(workspace, f"batch-retry:{retry['id']}")
    assert new_package["id"] != package_id
    assert new_package["retry_of_package_id"] == package_id
    assert new_package["status"] == "failed"
    assert (
        job_db.get_workspace_package(workspace, package_id)["package_manifest_hash"]
        == (async_package["package_manifest_hash"])
    )


def test_pending_cancel_reconciles_package_and_blocks_download(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-cancel"
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"payload")
    set_manifest(job_db, workspace, ["result.json"])
    monkeypatch.setattr(
        "server.app.services.release_package_dispatch.should_enqueue", lambda _size: True
    )
    accepted = service.package_dispatch(
        workspace,
        job_ids=[job["id"]],
        idempotency_key="cancel",
        created_by="user:test",
    )
    operation = accepted["operation"]
    package_id = json.loads(operation["target_spec_json"])["params"]["package_id"]
    job_db.transition_job_batch_operation(
        operation["id"], from_statuses=("pending",), to_status="cancelled"
    )

    detail = service.get_release_package(workspace, package_id)
    assert detail["status"] == "cancelled"
    assert detail["shareable"] is False
    try:
        service.resolve_workspace_package_download(workspace, package_id)
    except WorkspacePackageNotReadyError:
        pass
    else:  # pragma: no cover - explicit expected-failure assertion
        raise AssertionError("cancelled package unexpectedly became downloadable")


def test_one_thousand_lightweight_items_intake_and_keyset_pages(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-scale"
    job_db.create_workspace(workspace)
    set_manifest(job_db, workspace, ["result.json"])
    ids = [f"job-{index:04d}" for index in range(1000)]
    digest = hashlib.sha256(b"x").hexdigest()
    with job_db.write() as conn:
        conn.execute(
            """
            insert into jobs(
              id, workspace_id, source_type, source_id, title, status,
              workflow_revision_id, workflow_definition_hash, workflow_definition_snapshot_json
            )
            select 'job-' || lpad(g::text, 4, '0'), %s, 'test', g::text, g::text,
              'completed', 'revision-scale', 'frozen-hash', %s
            from generate_series(0, 999) as g
            """,
            (workspace, snapshot(["result.json"])),
        )
        conn.execute(
            """
            insert into job_artifacts(job_id, node_key, name, storage_key, size_bytes, content_hash)
            select id, 'produce', 'result.json',
              'jobs/' || workspace_id || '/' || id || '/.v/' || repeat('a', 32) || '/result.json',
              1, %s
            from jobs where workspace_id=%s
            """,
            (digest, workspace),
        )
    for job_id in ids:
        storage.objects[f"jobs/{workspace}/{job_id}/.v/{'a' * 32}/result.json"] = b"x"
    monkeypatch.setattr(
        "server.app.services.release_package_dispatch.should_enqueue", lambda _size: True
    )

    accepted = service.package_dispatch(
        workspace,
        job_ids=ids,
        idempotency_key="scale-1000",
        created_by="user:scale",
    )
    operation = accepted["operation"]
    package_id = json.loads(operation["target_spec_json"])["params"]["package_id"]
    assert operation["items_total"] == 1000
    assert job_db.release_package_counts(package_id) == {"pending": 1000}

    for kind, limit in (("jobs", 37), ("items", 41)):
        seen = []
        cursor = None
        while True:
            page = (
                service.release_jobs_page(workspace, package_id, limit=limit, after_seq=cursor)
                if kind == "jobs"
                else service.release_items_page(
                    workspace, package_id, limit=limit, after_seq=cursor
                )
            )
            seen.extend(row["seq"] for row in page[kind])
            cursor = page["next_cursor"]
            if cursor is None:
                break
        assert seen == list(range(1000))


def test_operation_attach_crash_replays_same_async_handle(job_db, settings, monkeypatch) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-attach-replay"
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"payload")
    set_manifest(job_db, workspace, ["result.json"])
    monkeypatch.setattr(
        "server.app.services.release_package_dispatch.should_enqueue", lambda _s: True
    )
    kwargs = {
        "job_ids": [job["id"]],
        "idempotency_key": "attach-replay",
        "created_by": "user:test",
    }
    accepted = service.package_dispatch(workspace, **kwargs)
    operation = accepted["operation"]
    package_id = json.loads(operation["target_spec_json"])["params"]["package_id"]
    with job_db.write() as conn:
        conn.execute("update workspace_packages set operation_id='' where id=%s", (package_id,))

    def sync_build_must_not_run(*_args, **_kwargs):
        raise AssertionError("idempotent async replay fell back to synchronous build")

    monkeypatch.setattr(service.builder, "build", sync_build_must_not_run)
    replayed = service.package_dispatch(workspace, **kwargs)
    assert replayed["operation"]["id"] == operation["id"]
    assert replayed["result"] is None
    assert job_db.get_workspace_package(workspace, package_id)["operation_id"] == operation["id"]


def test_package_finalizes_only_after_last_chunk(job_db, settings, monkeypatch) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-chunked-completion"
    jobs = [create_job(job_db, workspace, f"job-{index}") for index in range(5)]
    for job in jobs:
        put_artifact(job_db, storage, job, f"payload-{job['source_id']}".encode())
    set_manifest(job_db, workspace, ["result.json"])
    monkeypatch.setattr(
        "server.app.services.release_package_dispatch.should_enqueue", lambda _s: True
    )
    monkeypatch.setattr(
        "server.app.services.job_batch_operations.feeder.JOB_BATCH_OPS_CHUNK_SIZE", 2
    )
    accepted = service.package_dispatch(
        workspace,
        job_ids=[job["id"] for job in jobs],
        idempotency_key="chunked-completion",
        created_by="user:test",
    )
    operation = accepted["operation"]
    package_id = json.loads(operation["target_spec_json"])["params"]["package_id"]
    complete_calls = 0
    original_complete = service.complete_operation

    def counted_complete(*args, **kwargs):
        nonlocal complete_calls
        complete_calls += 1
        counts = job_db.count_job_batch_operation_results(str(operation["id"]))
        assert counts.get("succeeded") == len(jobs)
        return original_complete(*args, **kwargs)

    monkeypatch.setattr(service, "complete_operation", counted_complete)
    feeder = _feeder(job_db, settings, service)
    for next_index in (2, 4):
        assert feeder.consume_once() is True
        current = job_db.get_job_batch_operation(str(operation["id"]))
        assert current["status"] == "pending"
        assert current["next_index"] == next_index
        assert complete_calls == 0
        assert job_db.get_workspace_package(workspace, package_id)["status"] in {
            "queued",
            "building",
        }

    assert feeder.consume_once() is True
    completed = job_db.get_job_batch_operation(str(operation["id"]))
    assert completed["status"] == "completed"
    assert completed["succeeded_count"] == len(jobs)
    assert complete_calls == 1
    assert job_db.get_workspace_package(workspace, package_id)["status"] == "ready"


def test_finalize_demotions_update_operation_results_and_retry(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-finalize-demotions"
    bad = create_job(job_db, workspace, "bad")
    good = create_job(job_db, workspace, "good")
    put_artifact(job_db, storage, bad, b"bad")
    put_artifact(job_db, storage, good, b"good")
    set_manifest(job_db, workspace, ["result.json"])
    monkeypatch.setattr(
        "server.app.services.release_package_dispatch.should_enqueue", lambda _s: True
    )
    accepted = service.package_dispatch(
        workspace,
        job_ids=[bad["id"], good["id"]],
        idempotency_key="finalize-demotions",
        created_by="user:test",
    )
    operation = accepted["operation"]
    original_write_zip = service.objects.write_zip
    injected = False

    def fail_first_zip(*args, **kwargs):
        nonlocal injected
        if not injected:
            injected = True
            raise ReleasePackageZipJobError(str(bad["id"]), "snapshot_read_failed", "injected")
        return original_write_zip(*args, **kwargs)

    monkeypatch.setattr(service.objects, "write_zip", fail_first_zip)
    _drain(_feeder(job_db, settings, service))

    completed = job_db.get_job_batch_operation(str(operation["id"]))
    assert completed["status"] == "completed"
    assert (completed["succeeded_count"], completed["failed_count"]) == (1, 1)
    results = job_db.list_job_batch_operation_results_page(str(operation["id"]), limit=10)
    by_job = {str(row["job_id"]): row for row in results}
    assert by_job[str(bad["id"])]["status"] == "failed"
    assert by_job[str(bad["id"])]["reason_code"] == "snapshot_read_failed"
    assert by_job[str(good["id"])]["status"] == "succeeded"

    retry = submit_retry_failed(job_db, workspace, str(operation["id"]), created_by="user:retry")
    retry_spec = json.loads(retry["target_spec_json"])
    assert retry_spec["job_ids"] == [bad["id"]]
    _drain(_feeder(job_db, settings, service))
    retry_package = job_db.get_release_package_by_idempotency(
        workspace, f"batch-retry:{retry['id']}"
    )
    assert retry_package["status"] == "ready"
    assert retry_package["id"] != json.loads(operation["target_spec_json"])["params"]["package_id"]


def test_legacy_empty_params_operation_and_retry_complete_as_legacy(job_db, settings) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-legacy-in-flight"
    good = create_job(job_db, workspace, "good")
    waiting = create_job(job_db, workspace, "waiting", status="queued")
    put_artifact(job_db, storage, good, b"legacy-good")
    operation = submit_operation(
        job_db,
        workspace,
        "package",
        [good["id"], waiting["id"]],
        {},
        "user:legacy",
    )

    _drain(_feeder(job_db, settings, service))

    completed = job_db.get_job_batch_operation(str(operation["id"]))
    assert completed["status"] == "completed"
    assert (completed["succeeded_count"], completed["failed_count"]) == (1, 1)
    output = json.loads(completed["output_json"])
    assert output["package_filename"].startswith("workspace-jobs-")
    assert output["download_url"].endswith(output["package_filename"])
    package = job_db.list_workspace_packages(workspace, limit=10)[0]
    assert package["kind"] == "legacy"
    assert package["release_manifest_revision"] == -1
    assert job_db.list_release_package_jobs(int(package["id"])) == []
    package_path = settings.packages_dir / f"workspace-{workspace}" / output["package_filename"]
    with zipfile.ZipFile(package_path) as archive:
        assert archive.read(f"{good['id']}/result.json") == b"legacy-good"

    job_db.update_job_status(str(waiting["id"]), "completed")
    put_artifact(job_db, storage, waiting, b"legacy-retry")
    retry = submit_retry_failed(job_db, workspace, str(operation["id"]), created_by="user:retry")
    assert json.loads(retry["target_spec_json"])["params"] == {}
    _drain(_feeder(job_db, settings, service))

    retry_completed = job_db.get_job_batch_operation(str(retry["id"]))
    assert retry_completed["status"] == "completed"
    assert (retry_completed["succeeded_count"], retry_completed["failed_count"]) == (1, 0)
    retry_output = json.loads(retry_completed["output_json"])
    retry_path = settings.packages_dir / f"workspace-{workspace}" / retry_output["package_filename"]
    with zipfile.ZipFile(retry_path) as archive:
        assert archive.read(f"{waiting['id']}/result.json") == b"legacy-retry"
    packages = job_db.list_workspace_packages(workspace, limit=10)
    assert len(packages) == 2
    assert {row["kind"] for row in packages} == {"legacy"}


def test_new_async_empty_manifest_cannot_use_legacy_package_operation(
    client_factory, monkeypatch
) -> None:
    async def idle_hosted_feeder(_feeder) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr("server.app.startup_tasks.consume_job_batch_operations", idle_hosted_feeder)
    with client_factory(fresh=True) as client:
        workspace = "release-new-empty-manifest"
        response = client.post("/api/workspaces", json={"id": workspace, "name": "Release"})
        assert response.status_code == 200, response.text
        storage = FakeObjectStorage()
        client.app.state.job_artifact_objects.storage = storage
        job_db = client.app.state.job_db
        job = create_job(job_db, workspace, "job")
        put_artifact(job_db, storage, job, b"immutable-only")
        monkeypatch.setattr(
            "server.app.services.release_package_dispatch.should_enqueue", lambda _size: True
        )

        accepted = client.post(
            f"/api/workspaces/{workspace}/jobs/package",
            json={"job_ids": [job["id"]], "idempotency_key": "new-empty-async"},
        )
        assert accepted.status_code == 202, accepted.text
        package = job_db.get_release_package_by_idempotency(workspace, "new-empty-async")
        operation = job_db.get_job_batch_operation(str(package["operation_id"]))
        params = json.loads(operation["target_spec_json"])["params"]
        assert params == {"package_id": int(package["id"])}
        service = make_service(job_db, client.app.state.settings, storage)
        feeder = _feeder(job_db, client.app.state.settings, service)
        assert feeder.consume_once() is True
        assert feeder.consume_once() is False

        completed = job_db.get_job_batch_operation(str(operation["id"]))
        assert completed["status"] == "completed"
        assert completed["failed_count"] == 1
        output = json.loads(completed["output_json"])
        assert output["package_status"] == "failed"
        assert output["download_url"] is None
        package = job_db.get_workspace_package(workspace, int(package["id"]))
        assert package["kind"] == "immutable"
        assert package["status"] == "failed"
        assert package["release_manifest_revision"] == 0
        packages_dir = client.app.state.settings.packages_dir / f"workspace-{workspace}"
        assert list(packages_dir.glob("workspace-jobs-*.zip")) == []


def _claim_with_success(job_db, workspace, kind, job_id, params):
    operation = submit_operation(job_db, workspace, kind, [job_id], params, "user:completion-test")
    claimed = job_db.claim_job_batch_operation()
    assert claimed is not None and claimed["id"] == operation["id"]
    job_db.insert_job_batch_operation_results(
        str(operation["id"]),
        [
            {
                "seq": 0,
                "job_id": job_id,
                "status": "succeeded",
                "reason_code": None,
                "message": None,
                "payload": {"job_id": job_id, "status": "succeeded"},
            }
        ],
    )
    return claimed


@pytest.mark.parametrize(
    "kind", ["rerun", "delete", "pause", "resume", "upgrade_workflow", "clear_packed"]
)
def test_non_package_completion_skips_package_lock_and_lookup(
    job_db, settings, monkeypatch, kind
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = f"release-completion-{kind}"
    job = create_job(job_db, workspace, "job")
    claimed = _claim_with_success(job_db, workspace, kind, str(job["id"]), {})
    executors = _feeder(job_db, settings, service).executors
    lock_calls = []
    control_calls = []
    lookup_calls = []
    original_control = completion.control_package_id
    original_lookup = job_db.get_release_package_by_idempotency

    def record_lock(workspace_id, package_id):
        lock_calls.append((workspace_id, package_id))
        return nullcontext()

    def record_control(job_db_arg, operation):
        control_calls.append(str(operation["id"]))
        return original_control(job_db_arg, operation)

    def record_lookup(workspace_id, key):
        lookup_calls.append((workspace_id, key))
        return original_lookup(workspace_id, key)

    monkeypatch.setattr(executors.packages.builder, "package_lock", record_lock)
    monkeypatch.setattr(completion, "control_package_id", record_control)
    monkeypatch.setattr(job_db, "get_release_package_by_idempotency", record_lookup)
    output, bookkeeping, advanced = completion.run_completion(
        executors,
        job_db,
        workspace,
        kind,
        str(claimed["id"]),
        1,
        None,
        [],
        json.loads(str(claimed["target_spec_json"])),
        False,
        1,
    )

    assert output is None
    assert bookkeeping["counts"] == {"succeeded": 1}
    assert advanced["status"] == "completed"
    assert advanced["next_index"] == 1
    assert advanced["succeeded_count"] == 1
    assert lock_calls == []
    assert control_calls == []
    assert lookup_calls == []


def test_immutable_completion_finalizes_and_advances_under_package_lock(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-completion-immutable"
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"payload")
    set_manifest(job_db, workspace, ["result.json"])
    accepted = service.intake.accept(
        workspace, job_ids=[job["id"]], idempotency_key="completion-lock", created_by="user:test"
    )
    package_id = int(accepted["package"]["id"])
    claimed = _claim_with_success(
        job_db, workspace, "package", str(job["id"]), {"package_id": package_id}
    )
    job_db.set_release_package_operation(package_id, str(claimed["id"]))
    service.build_operation_chunk(workspace, package_id, [str(job["id"])])
    lock_calls = []
    control_calls = []
    original_lock = service.builder.package_lock
    original_control = completion.control_package_id

    def record_lock(workspace_id, actual_package_id):
        lock_calls.append((workspace_id, actual_package_id))
        return original_lock(workspace_id, actual_package_id)

    def record_control(job_db_arg, operation):
        control_calls.append(str(operation["id"]))
        return original_control(job_db_arg, operation)

    monkeypatch.setattr(service.builder, "package_lock", record_lock)
    monkeypatch.setattr(completion, "control_package_id", record_control)
    output, bookkeeping, advanced = completion.run_completion(
        _feeder(job_db, settings, service).executors,
        job_db,
        workspace,
        "package",
        str(claimed["id"]),
        1,
        None,
        [],
        json.loads(str(claimed["target_spec_json"])),
        False,
        1,
    )

    assert output["package_status"] == "ready"
    assert bookkeeping["counts"] == {"succeeded": 1}
    assert advanced["status"] == "completed"
    assert advanced["succeeded_count"] == 1
    assert lock_calls == [(workspace, package_id), (workspace, package_id)]
    assert control_calls == [str(claimed["id"])]


def test_immutable_completion_missing_id_fails_without_none_lock(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-completion-missing-id"
    job = create_job(job_db, workspace, "job")
    operation = submit_operation(
        job_db,
        workspace,
        "package",
        [job["id"]],
        {"batch_operation_id": "malformed"},
        "user:completion-test",
    )
    claimed = job_db.claim_job_batch_operation()
    assert claimed is not None and claimed["id"] == operation["id"]
    executors = _feeder(job_db, settings, service).executors
    lock_calls = []

    def record_lock(workspace_id, package_id):
        lock_calls.append((workspace_id, package_id))
        return nullcontext()

    monkeypatch.setattr(executors.packages.builder, "package_lock", record_lock)
    with pytest.raises(ValueError, match="immutable package operation has no package id"):
        completion.run_completion(
            executors,
            job_db,
            workspace,
            "package",
            str(claimed["id"]),
            0,
            None,
            [],
            json.loads(str(claimed["target_spec_json"])),
            False,
            1,
        )

    assert lock_calls == []
    current = job_db.get_job_batch_operation(str(claimed["id"]))
    assert current["status"] == "running"
    assert current["next_index"] == 0
