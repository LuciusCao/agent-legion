from __future__ import annotations

import hashlib
import io
import json
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest

from server.app.jobs.queries.job_filtering import JobListFilter
from server.app.services.job_batch_operations import BatchOpsExecutors, JobBatchOpsFeeder
from server.app.services.job_batch_operations.retry import submit_retry_failed
from tests.fakes.storage import FakeObjectStorage
from tests.services.artifact_release.release_package_helpers import (
    create_job,
    make_service,
    put_artifact,
    set_manifest,
)


def _feeder(job_db, settings, service) -> JobBatchOpsFeeder:
    return JobBatchOpsFeeder(
        job_db,
        settings,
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


def _drain(feeder: JobBatchOpsFeeder) -> None:
    while feeder.consume_once():
        pass


def test_same_key_filter_race_replays_winner_frozen_ids_everywhere(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service_a = make_service(job_db, settings, storage)
    service_b = make_service(job_db, settings, storage)
    workspace = "release-filter-race"
    for index in range(21):
        job = create_job(job_db, workspace, f"job-{index:02d}")
        put_artifact(job_db, storage, job, f"payload-{index}".encode())
    set_manifest(job_db, workspace, ["result.json"])
    monkeypatch.setattr(
        "server.app.services.release_package_dispatch.should_enqueue", lambda _s: True
    )

    from server.app.services import release_package_intake as intake_module

    check_barrier = threading.Barrier(2)
    winner_committed = threading.Event()
    original_check = intake_module.ReleasePackageIntakeService._check_existing
    original_resolve = intake_module.resolve_batch_selection
    original_intent = job_db.create_release_package_intent

    def checked(self, workspace_id, key, request_hash):
        existing = original_check(self, workspace_id, key, request_hash)
        check_barrier.wait(timeout=10)
        return existing

    def resolving(*args, **kwargs):
        if threading.current_thread().name == "B":
            assert winner_committed.wait(timeout=10)
            extra = create_job(job_db, workspace, "job-21")
            put_artifact(job_db, storage, extra, b"payload-21")
        return original_resolve(*args, **kwargs)

    def intent(**kwargs):
        result = original_intent(**kwargs)
        if threading.current_thread().name == "A":
            winner_committed.set()
        return result

    monkeypatch.setattr(intake_module.ReleasePackageIntakeService, "_check_existing", checked)
    monkeypatch.setattr(intake_module, "resolve_batch_selection", resolving)
    monkeypatch.setattr(job_db, "create_release_package_intent", intent)
    selection = JobListFilter(status="completed")

    def accept(service):
        return service.package_dispatch(
            workspace,
            job_ids=None,
            job_filter=selection,
            idempotency_key="same-filter-key",
            created_by="user:race",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a = pool.submit(lambda: accept(service_a))
        future_b = pool.submit(lambda: accept(service_b))
        accepted_a = future_a.result(timeout=20)
        accepted_b = future_b.result(timeout=20)

    operation_a = accepted_a["operation"]
    operation_b = accepted_b["operation"]
    assert operation_a["id"] == operation_b["id"]
    operation_id = operation_a["id"]
    package_id = json.loads(operation_a["target_spec_json"])["params"]["package_id"]
    frozen_ids = {str(row["job_id"]) for row in job_db.list_release_package_jobs(package_id)}
    operation_ids = set(json.loads(operation_a["target_spec_json"])["job_ids"])
    assert len(frozen_ids) == 21
    assert operation_ids == frozen_ids
    assert (
        json.loads(operation_b["target_spec_json"])["job_ids"]
        == json.loads(operation_a["target_spec_json"])["job_ids"]
    )

    _drain(_feeder(job_db, settings, service_a))
    result_ids = {
        str(row["job_id"])
        for row in job_db.list_job_batch_operation_results_page(operation_id, limit=1000)
    }
    assert result_ids == frozen_ids
    assert job_db.get_job_batch_operation(operation_id)["status"] == "completed"
    assert job_db.get_workspace_package(workspace, package_id)["status"] == "ready"


def test_accept_rejects_mixed_job_revision_and_artifact_generation(
    client_factory, monkeypatch
) -> None:
    with client_factory(fresh=True) as client:
        workspace = "release-source-generation-race"
        response = client.post("/api/workspaces", json={"id": workspace, "name": "Release"})
        assert response.status_code == 200, response.text
        storage = FakeObjectStorage()
        client.app.state.job_artifact_objects.storage = storage
        job_db = client.app.state.job_db
        job = create_job(job_db, workspace, "job")
        put_artifact(job_db, storage, job, b"old", attempt="old-generation")
        set_manifest(job_db, workspace, ["result.json"])
        original_rows = job_db.list_release_artifact_rows
        upgraded = False

        def upgrade_between_job_and_artifact_reads(workspace_id, job_ids):
            nonlocal upgraded
            if not upgraded:
                upgraded = True
                with job_db.write() as conn:
                    conn.execute(
                        """
                        update jobs
                        set workflow_revision_id='revision-new', workflow_definition_hash='new-hash',
                            execution_generation=execution_generation+1
                        where id=%s
                        """,
                        (job["id"],),
                    )
                put_artifact(job_db, storage, job, b"new", attempt="new-generation")
            return original_rows(workspace_id, job_ids)

        monkeypatch.setattr(
            job_db, "list_release_artifact_rows", upgrade_between_job_and_artifact_reads
        )
        request = {
            "job_ids": [job["id"]],
            "idempotency_key": "source-generation-race",
        }
        conflict = client.post(f"/api/workspaces/{workspace}/jobs/package", json=request)
        assert conflict.status_code == 409, conflict.text
        assert "changed during package acceptance" in conflict.json()["detail"]["message"]
        assert (
            job_db.get_release_package_by_idempotency(workspace, "source-generation-race") is None
        )

        accepted = client.post(f"/api/workspaces/{workspace}/jobs/package", json=request)
        assert accepted.status_code == 200, accepted.text
        package_id = int(accepted.json()["package_id"])
        package_job = job_db.list_release_package_jobs(package_id)[0]
        item = job_db.list_release_package_items(package_id)[0]
        assert package_job["workflow_revision_id"] == "revision-new"
        assert package_job["workflow_definition_hash"] == "new-hash"
        assert item["workflow_revision_id"] == "revision-new"
        assert item["source_storage_key"].endswith("/.v/new-generation/result.json")
        assert item["source_content_hash"] == hashlib.sha256(b"new").hexdigest()


def test_second_generation_retry_uses_immediate_parent_package(job_db, settings) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-retry-generations"
    good = create_job(job_db, workspace, "good")
    missing = create_job(job_db, workspace, "missing")
    put_artifact(job_db, storage, good, b"good")
    set_manifest(job_db, workspace, ["result.json"])
    accepted = service.intake.accept(
        workspace,
        job_ids=[good["id"], missing["id"]],
        idempotency_key="generation-original",
        created_by="user:test",
    )
    original_package_id = int(accepted["package"]["id"])
    original_operation = service.dispatcher.dispatch(workspace, accepted, "user:test")
    if original_operation["operation"] is None:
        operation = None
        from server.app.services.job_batch_operations.selection import submit_operation

        operation = submit_operation(
            job_db,
            workspace,
            "package",
            accepted["job_ids"],
            {"package_id": original_package_id},
            "user:test",
        )
        job_db.set_release_package_operation(original_package_id, str(operation["id"]))
    else:
        operation = original_operation["operation"]
    _drain(_feeder(job_db, settings, service))

    first_retry = submit_retry_failed(
        job_db, workspace, str(operation["id"]), created_by="user:retry-1"
    )
    _drain(_feeder(job_db, settings, service))
    first_package = job_db.get_release_package_by_idempotency(
        workspace, f"batch-retry:{first_retry['id']}"
    )
    assert first_package["retry_of_package_id"] == original_package_id

    second_retry = submit_retry_failed(
        job_db, workspace, str(first_retry["id"]), created_by="user:retry-2"
    )
    _drain(_feeder(job_db, settings, service))
    second_package = job_db.get_release_package_by_idempotency(
        workspace, f"batch-retry:{second_retry['id']}"
    )
    assert second_package["id"] != first_package["id"]
    assert second_package["retry_of_package_id"] == first_package["id"]


def test_concurrent_rebuild_uses_unique_temporary_files_and_identical_zip(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-rebuild-race"
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"payload")
    set_manifest(job_db, workspace, ["result.json"])
    result = service.package(workspace, [job["id"]])
    package_id = result["package_id"]
    destination = service.builder._zip_path(workspace, package_id)
    destination.unlink()
    barrier = threading.Barrier(2)

    def rebuild(_index):
        barrier.wait(timeout=10)
        return service.builder.rebuild_download(workspace, package_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        paths = list(pool.map(rebuild, range(2)))
    payloads = [path.read_bytes() for path in paths]
    assert payloads[0] == payloads[1] == destination.read_bytes()
    assert (
        hashlib.sha256(payloads[0]).hexdigest()
        == hashlib.sha256(destination.read_bytes()).hexdigest()
    )
    with zipfile.ZipFile(io.BytesIO(payloads[0])) as archive:
        assert archive.testzip() is None
        assert (
            archive.read(job_db.list_release_package_items(package_id)[0]["entry_path"])
            == b"payload"
        )
    assert list(destination.parent.glob(f".{destination.name}.*.tmp")) == []


def test_finalize_failure_removes_pre_final_zip(job_db, settings, monkeypatch) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-finalize-failure"
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"payload")
    set_manifest(job_db, workspace, ["result.json"])

    def fail_finalize(*_args, **_kwargs):
        raise RuntimeError("injected finalize failure")

    monkeypatch.setattr(job_db, "finalize_release_package", fail_finalize)
    with pytest.raises(RuntimeError, match="injected finalize failure"):
        service.package(workspace, [job["id"]], idempotency_key="finalize-failure")
    package = job_db.get_release_package_by_idempotency(workspace, "finalize-failure")
    assert package["status"] == "building"
    assert not service.builder._zip_path(workspace, int(package["id"])).exists()


def test_post_replace_failure_does_not_unlink_successful_builders_destination(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-post-replace-failure"
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"payload")
    set_manifest(job_db, workspace, ["result.json"])
    result = service.package(workspace, [job["id"]])
    package_id = result["package_id"]
    destination = service.builder._zip_path(workspace, package_id)
    destination.unlink()
    original_package = service.builder._package
    calls: dict[str, int] = {}

    def flaky_package(workspace_id, requested_id):
        name = threading.current_thread().name
        calls[name] = calls.get(name, 0) + 1
        if name == "A" and calls[name] == 2:
            raise RuntimeError("injected post-replace DB failure")
        return original_package(workspace_id, requested_id)

    monkeypatch.setattr(service.builder, "_package", flaky_package)

    def rebuild(name):
        threading.current_thread().name = name
        try:
            return service.builder.rebuild_download(workspace, package_id)
        except RuntimeError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(rebuild, ("A", "B")))

    assert isinstance(outcomes[0], RuntimeError)
    assert "injected post-replace DB failure" in str(outcomes[0])
    assert outcomes[1] == destination
    assert destination.exists()
    payload = outcomes[1].read_bytes()
    assert payload == destination.read_bytes()
    assert (
        hashlib.sha256(payload).hexdigest() == hashlib.sha256(destination.read_bytes()).hexdigest()
    )
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        assert archive.testzip() is None
        assert (
            archive.read(job_db.list_release_package_items(package_id)[0]["entry_path"])
            == b"payload"
        )


def _lock_worker(dsn, data_dir, workspace, package_id, attempted, acquired, release, done):
    from pathlib import Path

    from server.app.jobs import JobQueries
    from server.app.services.release_package_build import ReleasePackageBuildService
    from server.app.settings import load_settings

    settings = load_settings(data_dir=Path(data_dir))
    builder = ReleasePackageBuildService(JobQueries(dsn, settings.jobs_dir), settings, None)
    attempted.set()
    with builder.package_lock(workspace, package_id):
        acquired.set()
        release.wait(timeout=10)
    done.set()


def test_package_file_lock_excludes_other_processes(job_db, settings) -> None:
    import multiprocessing

    context = multiprocessing.get_context("spawn")
    a_attempted = context.Event()
    a_acquired = context.Event()
    b_attempted = context.Event()
    b_acquired = context.Event()
    release = context.Event()
    a_done = context.Event()
    b_done = context.Event()
    args = (
        str(job_db.dsn_identity),
        str(settings.data_dir),
        "release-process-lock",
        1,
    )
    process_a = context.Process(
        target=_lock_worker, args=(*args, a_attempted, a_acquired, release, a_done)
    )
    process_b = context.Process(
        target=_lock_worker, args=(*args, b_attempted, b_acquired, release, b_done)
    )
    process_a.start()
    assert a_acquired.wait(timeout=20)
    process_b.start()
    assert b_attempted.wait(timeout=20)
    assert not b_acquired.is_set()
    assert not b_done.is_set()
    release.set()
    assert a_done.wait(timeout=20)
    assert b_done.wait(timeout=20)
    process_a.join(timeout=20)
    process_b.join(timeout=20)
    assert not process_a.is_alive()
    assert not process_b.is_alive()


def test_delete_before_rebuild_fails_state_recheck_without_replace(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-delete-first"
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"payload")
    set_manifest(job_db, workspace, ["result.json"])
    result = service.package(workspace, [job["id"]])
    package_id = result["package_id"]
    destination = service.builder._zip_path(workspace, package_id)

    def replace_must_not_run(*_args, **_kwargs):
        raise AssertionError("rebuild replaced a deleted package")

    from server.app.services.job_errors import NotFoundError

    monkeypatch.setattr(service.objects, "write_zip", replace_must_not_run)
    service.delete_workspace_package(workspace, package_id)
    with pytest.raises(NotFoundError, match="Immutable package not found"):
        service.builder.rebuild_download(workspace, package_id)
    assert not destination.exists()
    assert job_db.get_workspace_package(workspace, package_id) is None


def test_delete_waits_for_pre_replace_rebuild_then_cleans_final_zip(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-delete-waits"
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"payload")
    set_manifest(job_db, workspace, ["result.json"])
    result = service.package(workspace, [job["id"]])
    package_id = result["package_id"]
    destination = service.builder._zip_path(workspace, package_id)
    destination.unlink()
    original_write = service.objects.write_zip
    original_delete = job_db.delete_workspace_package
    write_started = threading.Event()
    allow_write = threading.Event()
    delete_called = threading.Event()

    def blocked_write(*args, **kwargs):
        write_started.set()
        assert allow_write.wait(timeout=10)
        return original_write(*args, **kwargs)

    def marked_delete(*args, **kwargs):
        delete_called.set()
        return original_delete(*args, **kwargs)

    monkeypatch.setattr(service.objects, "write_zip", blocked_write)
    monkeypatch.setattr(job_db, "delete_workspace_package", marked_delete)
    with ThreadPoolExecutor(max_workers=2) as pool:
        rebuild = pool.submit(service.builder.rebuild_download, workspace, package_id)
        assert write_started.wait(timeout=10)
        deletion = pool.submit(service.delete_workspace_package, workspace, package_id)
        assert not delete_called.is_set()
        allow_write.set()
        assert rebuild.result(timeout=20) == destination
        deletion.result(timeout=20)
    assert not destination.exists()
    assert job_db.get_workspace_package(workspace, package_id) is None


def test_direct_terminal_package_writes_are_centralized_in_locked_builder() -> None:
    import ast
    from pathlib import Path

    services = Path(__file__).resolve().parents[3] / "server" / "app" / "services"
    offenders = []
    for path in services.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"cancel_release_package", "fail_release_package"}
                and path.name != "release_package_build.py"
            ):
                offenders.append(f"{path.relative_to(services)}:{node.lineno}")
    assert offenders == []


@pytest.mark.parametrize("cleanup_kind", ["cancel", "fail", "delete"])
def test_initial_finalize_hard_crash_is_cleaned_by_locked_lifecycle(
    job_db, settings, monkeypatch, cleanup_kind: str
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = f"release-initial-finalize-{cleanup_kind}"
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"payload")
    set_manifest(job_db, workspace, ["result.json"])
    accepted = service.intake.accept(
        workspace, job_ids=[job["id"]], idempotency_key=None, created_by="user:test"
    )
    package_id = int(accepted["package"]["id"])
    destination = service.builder._zip_path(workspace, package_id)
    original_write = service.objects.write_zip
    write_started = threading.Event()
    allow_write = threading.Event()
    cleanup_called = threading.Event()

    def blocked_write(*args, **kwargs):
        write_started.set()
        assert allow_write.wait(timeout=10)
        return original_write(*args, **kwargs)

    def interrupt_finalize(*_args, **_kwargs):
        raise KeyboardInterrupt()

    cleanup_method = {
        "cancel": "cancel_release_package",
        "fail": "fail_release_package",
        "delete": "delete_workspace_package",
    }[cleanup_kind]
    original_cleanup = getattr(job_db, cleanup_method)

    def marked_cleanup(*args, **kwargs):
        cleanup_called.set()
        return original_cleanup(*args, **kwargs)

    monkeypatch.setattr(service.objects, "write_zip", blocked_write)
    monkeypatch.setattr(job_db, "finalize_release_package", interrupt_finalize)
    monkeypatch.setattr(job_db, cleanup_method, marked_cleanup)

    def cleanup():
        if cleanup_kind == "cancel":
            return service.builder.cancel(workspace, package_id)
        if cleanup_kind == "fail":
            return service.builder.fail(workspace, package_id, "terminal failure")
        return service.delete_workspace_package(workspace, package_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        finalizing = pool.submit(service.builder.build, workspace, package_id)
        assert write_started.wait(timeout=10)
        cleaning = pool.submit(cleanup)
        assert not cleanup_called.is_set()
        allow_write.set()
        with pytest.raises(KeyboardInterrupt):
            finalizing.result(timeout=20)
        cleaning.result(timeout=20)

    assert cleanup_called.is_set()
    assert not destination.exists()
    package = job_db.get_workspace_package(workspace, package_id)
    if cleanup_kind == "delete":
        assert package is None
    else:
        assert package["status"] == {"cancel": "cancelled", "fail": "failed"}[cleanup_kind]
    from server.app.services.workspace_package_lifecycle import (
        WorkspacePackageNotFoundError,
        WorkspacePackageNotReadyError,
    )

    expected_error = (
        WorkspacePackageNotFoundError if cleanup_kind == "delete" else WorkspacePackageNotReadyError
    )
    with pytest.raises(expected_error):
        service.resolve_workspace_package_download(workspace, package_id)


def test_zip_write_path_lock_matrix_covers_finalize_rebuild_reconcile_and_delete() -> None:
    import inspect

    from server.app.services.release_package_build import ReleasePackageBuildService
    from server.app.services.release_package_records import ReleasePackageRecordService
    from server.app.services.workspace_package_lifecycle import WorkspacePackageLifecycleMixin

    for method_name in ("_finalize_claimed", "rebuild_download", "cancel", "fail"):
        source = inspect.getsource(getattr(ReleasePackageBuildService, method_name))
        assert "with self.package_lock" in source, method_name
    reconcile = inspect.getsource(ReleasePackageRecordService.reconcile)
    assert "self.builder.cancel" in reconcile
    assert "self.builder.fail" in reconcile
    deletion = inspect.getsource(WorkspacePackageLifecycleMixin.delete_workspace_package)
    assert "with self.builder.package_lock" in deletion
    from server.app.services.workspace_package_artifacts import resolve_immutable_download

    download = inspect.getsource(resolve_immutable_download)
    assert "with service.builder.package_lock" in download
    assert "service.records.reconcile" in download


def _identity_package(job_db, settings, workspace: str):
    storage = FakeObjectStorage()
    from tests.services.artifact_release.release_package_helpers import make_service

    service = make_service(job_db, settings, storage)
    job = create_job(job_db, workspace, "identity-race")
    put_artifact(job_db, storage, job, b"identity-race")
    set_manifest(job_db, workspace, ["result.json"])
    result = service.package(workspace, [str(job["id"])], idempotency_key="identity-race")
    return service, int(result["package_id"])


def test_concurrent_rename_is_last_write_wins_with_actual_return_rows(
    job_db, settings, monkeypatch
) -> None:
    service, package_id = _identity_package(job_db, settings, "identity-rename-race")
    workspace = "identity-rename-race"
    original = job_db.update_workspace_package
    first_entered = threading.Event()
    release_first = threading.Event()

    def gated_update(*args, **kwargs):
        if kwargs.get("name") == "first":
            first_entered.set()
            assert release_first.wait(timeout=10)
        return original(*args, **kwargs)

    monkeypatch.setattr(job_db, "update_workspace_package", gated_update)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first_future = pool.submit(
            service.update_workspace_package,
            workspace,
            package_id,
            name="first",
            locked=False,
        )
        assert first_entered.wait(timeout=10)
        second = service.update_workspace_package(workspace, package_id, name="second", locked=True)
        release_first.set()
        first = first_future.result(timeout=20)

    current = job_db.get_workspace_package(workspace, package_id)
    assert (second["name"], second["locked"]) == ("second", 1)
    assert (first["name"], first["locked"]) == ("first", 0)
    assert (current["name"], current["locked"]) == ("first", 0)
    assert current["updated_at"] >= second["updated_at"]


def test_rename_delete_race_returns_not_found_instead_of_false_success(
    job_db, settings, monkeypatch
) -> None:
    service, package_id = _identity_package(job_db, settings, "identity-delete-race")
    workspace = "identity-delete-race"
    original = job_db.update_workspace_package
    update_entered = threading.Event()
    finish_delete = threading.Event()

    def delete_before_update(*args, **kwargs):
        update_entered.set()
        assert finish_delete.wait(timeout=10)
        return original(*args, **kwargs)

    monkeypatch.setattr(job_db, "update_workspace_package", delete_before_update)
    from server.app.services.workspace_package_lifecycle import WorkspacePackageNotFoundError

    with ThreadPoolExecutor(max_workers=2) as pool:
        renaming = pool.submit(
            service.update_workspace_package, workspace, package_id, name="too-late"
        )
        assert update_entered.wait(timeout=10)
        service.delete_workspace_package(workspace, package_id)
        finish_delete.set()
        with pytest.raises(WorkspacePackageNotFoundError):
            renaming.result(timeout=20)

    assert job_db.get_workspace_package(workspace, package_id) is None
