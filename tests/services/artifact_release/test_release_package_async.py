from __future__ import annotations

import hashlib
import json

from server.app.services.job_batch_operations import BatchOpsExecutors, JobBatchOpsFeeder
from server.app.services.job_batch_operations.retry import submit_retry_failed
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
