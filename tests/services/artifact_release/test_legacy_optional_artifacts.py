from __future__ import annotations

import json

import pytest

from server.app.jobs.queries.workspace_release_manifests import release_manifest_hash
from server.app.services import release_package_intake as intake_module
from server.app.services.job_batch_operations import BatchOpsExecutors, JobBatchOpsFeeder
from server.app.services.job_errors import InvalidOperationError
from server.app.services.release_package_intake import ReleasePackageConflictError
from tests.fakes.storage import FakeObjectStorage
from tests.services.artifact_release.release_package_helpers import (
    create_job,
    make_service,
    put_artifact,
    set_manifest,
    write_local_artifact,
)

_GENERIC_NAMES = ["metadata.json", "report.md", "result.json"]


def _seed_backfilled_manifest(job_db, workspace: str, names: list[str]) -> None:
    with job_db.write() as conn:
        conn.execute(
            "insert into workspace_release_manifests("
            "id, workspace_id, revision, artifact_names_json, optional_artifact_names_json,"
            " manifest_hash, created_by) values ("
            "'backfilled', %s, 1, %s, %s, %s, 'schema-v108-backfill')",
            (
                workspace,
                json.dumps(names, separators=(",", ":")),
                json.dumps(_GENERIC_NAMES, separators=(",", ":")),
                release_manifest_hash(names),
            ),
        )


def _drain(feeder: JobBatchOpsFeeder) -> None:
    while feeder.consume_once():
        pass


def test_explicit_generic_file_missing_discards_valid_custom_items(job_db, settings) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-explicit-generic"
    job = create_job(job_db, workspace, "job", outputs=["output.json"])
    put_artifact(job_db, storage, job, b"custom", name="output.json")
    set_manifest(job_db, workspace, ["output.json", "result.json"])

    result = service.package(workspace, [job["id"]])

    assert result["package_status"] == "failed"
    assert result["results"][0]["reason_code"] == "artifact_missing"
    assert "result.json" in result["results"][0]["message"]
    assert job_db.list_release_package_items(result["package_id"]) == []


def test_new_workspace_empty_manifest_still_fails_with_valid_job_output(job_db, settings) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-new-empty"
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"available-but-undeclared")

    result = service.package(workspace, [job["id"]])

    assert result["package_status"] == "failed"
    assert result["results"][0]["reason_code"] == "empty_release_manifest"
    assert job_db.list_release_package_items(result["package_id"]) == []


def test_backfilled_optional_scope_is_shared_by_sync_async_and_retry(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-backfilled-sync-async"
    good = create_job(job_db, workspace, "good", outputs=["output.json"])
    bad = create_job(job_db, workspace, "bad", outputs=["output.json"])
    put_artifact(job_db, storage, good, b"good", name="output.json")
    names = sorted([*_GENERIC_NAMES, "output.json"])
    _seed_backfilled_manifest(job_db, workspace, names)

    sync = service.package(workspace, [good["id"], bad["id"]], idempotency_key="backfilled-sync")
    assert sync["package_status"] == "ready_with_failures"
    assert [job["status"] for job in sync["results"]] == ["succeeded", "failed"]
    assert sync["results"][1]["reason_code"] == "artifact_missing"
    assert [
        (item["job_id"], item["artifact_name"])
        for item in job_db.list_release_package_items(sync["package_id"])
    ] == [(good["id"], "output.json")]

    monkeypatch.setattr(
        "server.app.services.release_package_dispatch.should_enqueue", lambda _size: True
    )
    accepted = service.package_dispatch(
        workspace,
        job_ids=[good["id"], bad["id"]],
        idempotency_key="backfilled-async",
        created_by="user:test",
    )
    operation = accepted["operation"]
    package_id = json.loads(operation["target_spec_json"])["params"]["package_id"]
    feeder = JobBatchOpsFeeder(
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
    _drain(feeder)

    async_package = job_db.get_workspace_package(workspace, package_id)
    assert async_package["status"] == "ready_with_failures"
    assert async_package["release_manifest_id"] == "backfilled"
    assert async_package["release_manifest_revision"] == 1
    assert async_package["release_manifest_hash"] == release_manifest_hash(names)
    assert [
        (item["job_id"], item["artifact_name"])
        for item in job_db.list_release_package_items(package_id)
    ] == [(good["id"], "output.json")]

    put_artifact(job_db, storage, bad, b"bad-now-available", name="output.json")
    monkeypatch.setattr(
        "server.app.services.release_package_dispatch.should_enqueue", lambda _size: False
    )
    retry = service.retry_package_dispatch(
        workspace,
        sync["package_id"],
        idempotency_key="backfilled-retry",
        created_by="user:retry",
    )

    assert retry["operation"] is None
    assert retry["result"]["package_status"] == "ready"
    assert retry["result"]["results"][0]["job_id"] == bad["id"]
    assert [
        (item["job_id"], item["artifact_name"])
        for item in job_db.list_release_package_items(retry["result"]["package_id"])
    ] == [(bad["id"], "output.json")]


@pytest.mark.parametrize("hashless", [False, True], ids=["hashed", "hashless"])
def test_optional_generic_registered_but_unreadable_still_fails(
    job_db, settings, hashless: bool
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-opt-read-hashless" if hashless else "release-opt-read-hashed"
    job = create_job(job_db, workspace, "job", outputs=["output.json"])
    put_artifact(job_db, storage, job, b"custom", name="output.json")
    generic = put_artifact(
        job_db,
        storage,
        job,
        b"report",
        name="report.md",
        content_hash="" if hashless else None,
    )
    del storage.objects[generic["storage_key"]]
    _seed_backfilled_manifest(job_db, workspace, sorted([*_GENERIC_NAMES, "output.json"]))

    result = service.package(workspace, [job["id"]])

    assert result["package_status"] == "failed"
    assert result["results"][0]["reason_code"] == "source_version_unavailable"
    items = job_db.list_release_package_items(result["package_id"])
    if hashless:
        assert items == []
    else:
        assert {item["artifact_name"] for item in items} == {"output.json", "report.md"}
        assert {item["status"] for item in items} == {"failed"}
        assert job_db.list_release_package_items(result["package_id"], ready_only=True) == []


def test_optional_generic_local_read_error_is_not_a_missing_file(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-optional-local-error"
    job = create_job(job_db, workspace, "job", outputs=["output.json"])
    put_artifact(job_db, storage, job, b"custom", name="output.json")
    write_local_artifact(job, settings, b"report", name="report.md")
    _seed_backfilled_manifest(job_db, workspace, sorted([*_GENERIC_NAMES, "output.json"]))
    original = intake_module.open_regular_at

    def fail_report(parent, name):
        if name == "report.md":
            raise OSError("injected local read failure")
        return original(parent, name)

    monkeypatch.setattr(intake_module, "open_regular_at", fail_report)
    result = service.package(workspace, [job["id"]])

    assert result["package_status"] == "failed"
    assert result["results"][0]["reason_code"] == "artifact_read_failed"
    assert "injected local read failure" in result["results"][0]["message"]
    assert job_db.list_release_package_items(result["package_id"]) == []


@pytest.mark.parametrize(
    "optional_document",
    ['["output.json"]', '"result.json"', '["result.json","result.json"]'],
    ids=["non-generic", "not-a-list", "duplicate"],
)
def test_retry_rejects_malformed_optional_metadata(
    job_db, settings, monkeypatch, optional_document: str
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-retry-optional-metadata"
    job = create_job(job_db, workspace, "missing", outputs=["output.json"])
    set_manifest(job_db, workspace, ["output.json"])
    original = service.package(workspace, [job["id"]])
    assert original["package_status"] == "failed"
    package = job_db.get_workspace_package(workspace, original["package_id"])
    frozen = service.intake._manifests.get_revision(workspace, package)
    frozen["optional_artifact_names_json"] = optional_document
    monkeypatch.setattr(service.intake._manifests, "get_revision", lambda *_args: frozen)

    with pytest.raises(InvalidOperationError, match="optional artifacts are invalid"):
        service.intake.accept_retry(
            workspace,
            original["package_id"],
            idempotency_key="retry-malformed-optional",
            created_by="user:retry",
        )

    assert job_db.get_release_package_by_idempotency(workspace, "retry-malformed-optional") is None


@pytest.mark.parametrize("mismatch", ["artifact_names_json", "manifest_hash", "missing"])
def test_retry_rejects_inconsistent_frozen_manifest_identity(
    job_db, settings, monkeypatch, mismatch: str
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = f"release-retry-manifest-{mismatch}"
    job = create_job(job_db, workspace, "missing")
    set_manifest(job_db, workspace, ["result.json"])
    original = service.package(workspace, [job["id"]])
    assert original["package_status"] == "failed"
    package = job_db.get_workspace_package(workspace, original["package_id"])
    if mismatch == "missing":
        monkeypatch.setattr(service.intake._manifests, "get_revision", lambda *_args: None)
    else:
        package = dict(package)
        key = (
            "release_manifest_json"
            if mismatch == "artifact_names_json"
            else "release_manifest_hash"
        )
        package[key] = "[]" if mismatch == "artifact_names_json" else "0" * 64
        monkeypatch.setattr(job_db, "get_workspace_package", lambda *_args: package)

    with pytest.raises(ReleasePackageConflictError, match="identity is inconsistent"):
        service.intake.accept_retry(
            workspace,
            original["package_id"],
            idempotency_key=f"retry-{mismatch}",
            created_by="user:retry",
        )

    assert job_db.get_release_package_by_idempotency(workspace, f"retry-{mismatch}") is None
