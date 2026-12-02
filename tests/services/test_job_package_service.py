from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from server.app.jobs import JobQueries
from server.app.services.job_packages import (
    JobPackageResult,
    WorkspacePackageLockedError,
)
from server.app.settings import Settings
from server.app.storage_paths import resolve_job_dir
from tests.fakes.storage import FakeObjectStorage
from tests.services.artifact_release.release_package_helpers import (
    make_service,
    set_manifest,
    snapshot,
)


def _create_settings(tmp_path: Path, database_url: str) -> Settings:
    # Match the paths produced by the job_db fixture.
    data_dir = tmp_path
    jobs_dir = data_dir / "jobs"
    logs_dir = data_dir / "logs"
    videos_dir = data_dir / "videos"
    packages_dir = data_dir / "packages"
    for path in [data_dir, jobs_dir, logs_dir, videos_dir, packages_dir]:
        path.mkdir(parents=True, exist_ok=True)
    return Settings(
        root_dir=tmp_path,
        data_dir=data_dir,
        videos_dir=videos_dir,
        logs_dir=logs_dir,
        packages_dir=packages_dir,
        jobs_dir=jobs_dir,
        config={},
        # The workflow catalog is DB-backed (schema v40): point at the test
        # database, not the shared dev default.
        database_url=database_url,
    )


def _create_job(
    job_db: JobQueries, workspace_id: str, source_id: str, status: str = "queued"
) -> dict[str, Any]:
    job_db.create_workspace(workspace_id)
    batch = job_db.create_run(
        "demo_workflow", "batch_by_ids", {"question_ids": [source_id]}, workspace_id
    )
    job = job_db.create_job(
        "demo_workflow",
        "question",
        source_id,
        batch["id"],
        f"Job {source_id}",
        ["extract_question"],
        workspace_id=workspace_id,
        workflow_revision_id=f"revision-{workspace_id}",
        workflow_definition_hash="frozen-hash",
        workflow_definition_snapshot_json=snapshot(["question_context.json"]),
    )
    if status != "queued":
        job_db.update_job_status(job["id"], status)
    set_manifest(job_db, workspace_id, ["question_context.json"])
    return job


def _write_artifact(job: dict[str, Any], settings: Settings) -> None:
    storage_dir = resolve_job_dir(job, settings.jobs_dir)
    storage_dir.mkdir(parents=True, exist_ok=True)
    (storage_dir / "question_context.json").write_text(
        '{"question_id":"' + job["source_id"] + '"}', encoding="utf-8"
    )


def test_package_returns_ordered_results_with_reason_codes(
    job_db: JobQueries, tmp_path: Path
) -> None:
    settings = _create_settings(tmp_path, str(job_db.dsn_identity))
    service = make_service(job_db, settings, FakeObjectStorage())

    workspace_id = "pkg-ws"
    completed_a = _create_job(job_db, workspace_id, "Q100", status="completed")
    _write_artifact(completed_a, settings)
    completed_b = _create_job(job_db, workspace_id, "Q101", status="completed")
    _write_artifact(completed_b, settings)
    incomplete = _create_job(job_db, workspace_id, "Q102", status="queued")
    _write_artifact(incomplete, settings)
    other_workspace_job = _create_job(job_db, "other-ws", "Q103", status="completed")
    _write_artifact(other_workspace_job, settings)

    job_ids = [
        completed_a["id"],
        other_workspace_job["id"],
        "missing-job",
        incomplete["id"],
        completed_b["id"],
    ]
    response: JobPackageResult = service.package(workspace_id, job_ids)

    results = response["results"]
    assert [r["job_id"] for r in results] == job_ids

    assert results[0]["status"] == "succeeded"
    assert results[0].get("reason_code") is None

    assert results[1]["status"] == "failed"
    assert results[1]["reason_code"] == "not_found"

    assert results[2]["status"] == "failed"
    assert results[2]["reason_code"] == "not_found"

    assert results[3]["status"] == "failed"
    assert results[3]["reason_code"] == "not_completed"

    assert results[4]["status"] == "succeeded"
    assert results[4].get("reason_code") is None

    assert response["succeeded_count"] == 2
    assert response["failed_count"] == 3
    assert response["package_filename"]
    assert response["download_url"]

    package_path = (
        settings.packages_dir / f"workspace-{workspace_id}" / response["package_filename"]
    )
    assert package_path.exists()
    assert package_path.stat().st_size > 0


def test_package_requires_at_least_one_eligible_job(job_db: JobQueries, tmp_path: Path) -> None:
    settings = _create_settings(tmp_path, str(job_db.dsn_identity))
    service = make_service(job_db, settings, FakeObjectStorage())

    workspace_id = "empty-pkg-ws"
    incomplete = _create_job(job_db, workspace_id, "Q200", status="queued")
    _write_artifact(incomplete, settings)

    response: JobPackageResult = service.package(workspace_id, [incomplete["id"]])

    assert response["results"][0]["status"] == "failed"
    assert response["results"][0]["reason_code"] == "not_completed"
    assert response["succeeded_count"] == 0
    assert response["failed_count"] == 1
    assert response.get("package_filename") is None
    assert response.get("download_url") is None


def test_package_creates_workspace_package_record_and_marks_jobs_packed(
    job_db: JobQueries, tmp_path: Path
) -> None:
    settings = _create_settings(tmp_path, str(job_db.dsn_identity))
    service = make_service(job_db, settings, FakeObjectStorage())

    workspace_id = "pkg-ws-record"
    completed_a = _create_job(job_db, workspace_id, "Q300", status="completed")
    _write_artifact(completed_a, settings)
    completed_b = _create_job(job_db, workspace_id, "Q301", status="completed")
    _write_artifact(completed_b, settings)

    response = service.package(workspace_id, [completed_a["id"], completed_b["id"]])

    assert response["succeeded_count"] == 2
    assert response["package_filename"]

    packages = job_db.list_workspace_packages(workspace_id)
    assert len(packages) == 1
    pkg = packages[0]
    assert pkg["job_count"] == 2
    assert pkg["size_bytes"] > 0
    assert pkg["name"] == "批次 (2个任务)"
    assert pkg["path"].startswith("packages/workspace-pkg-ws-record/")
    assert pkg["locked"] == 0

    assert job_db.get_job(completed_a["id"])["packed"] == 1
    assert job_db.get_job(completed_b["id"])["packed"] == 1


def test_package_preserves_source_and_unlisted_files(job_db: JobQueries, tmp_path: Path) -> None:
    settings = _create_settings(tmp_path, str(job_db.dsn_identity))
    service = make_service(job_db, settings, FakeObjectStorage())
    completed = _create_job(job_db, "pkg-ws-preserve", "Q325", status="completed")
    _write_artifact(completed, settings)
    job_dir = resolve_job_dir(completed, settings.jobs_dir)
    job_dir.mkdir(parents=True, exist_ok=True)
    preserved = {
        "source.mp4": b"\x00source-video\xff",
        "source_input.json": b'{"keep":"input"}',
        "intermediate.tmp": b"keep intermediate",
    }
    for name, content in preserved.items():
        (job_dir / name).write_bytes(content)

    response = service.package("pkg-ws-preserve", [completed["id"]])

    assert response["succeeded_count"] == 1
    assert {name: (job_dir / name).read_bytes() for name in preserved} == preserved


def test_clear_packed_status_keeps_package_history(job_db: JobQueries, tmp_path: Path) -> None:
    settings = _create_settings(tmp_path, str(job_db.dsn_identity))
    service = make_service(job_db, settings, FakeObjectStorage())

    workspace_id = "pkg-ws-clear-status"
    completed = _create_job(job_db, workspace_id, "Q350", status="completed")
    _write_artifact(completed, settings)
    service.package(workspace_id, [completed["id"]])
    packages_before = job_db.list_workspace_packages(workspace_id)

    results = service.clear_packed_status(workspace_id, [completed["id"]])

    assert results == [
        {
            "job_id": completed["id"],
            "status": "succeeded",
            "reason_code": None,
            "message": None,
        }
    ]
    assert job_db.get_job(completed["id"])["packed"] == 0
    assert job_db.list_workspace_packages(workspace_id) == packages_before


def test_clear_packed_status_rejects_jobs_outside_workspace(
    job_db: JobQueries, tmp_path: Path
) -> None:
    settings = _create_settings(tmp_path, str(job_db.dsn_identity))
    service = make_service(job_db, settings, FakeObjectStorage())
    job = _create_job(job_db, "other-workspace", "Q351", status="completed")
    job_db.set_jobs_packed([job["id"]], packed=1)

    results = service.clear_packed_status("target-workspace", [job["id"], "missing"])

    assert [result["reason_code"] for result in results] == [
        "not_found",
        "not_found",
    ]
    assert job_db.get_job(job["id"])["packed"] == 1


def test_workspace_package_lifecycle_respects_locked(job_db: JobQueries, tmp_path: Path) -> None:
    settings = _create_settings(tmp_path, str(job_db.dsn_identity))
    service = make_service(job_db, settings, FakeObjectStorage())

    workspace_id = "pkg-ws-lifecycle"
    completed = _create_job(job_db, workspace_id, "Q400", status="completed")
    _write_artifact(completed, settings)

    service.package(workspace_id, [completed["id"]])
    pkg = job_db.list_workspace_packages(workspace_id)[0]

    service.lock_workspace_package(workspace_id, pkg["id"], True)
    assert job_db.get_workspace_package(workspace_id, pkg["id"])["locked"] == 1

    with pytest.raises(WorkspacePackageLockedError):
        service.delete_workspace_package(workspace_id, pkg["id"])

    service.lock_workspace_package(workspace_id, pkg["id"], False)
    service.delete_workspace_package(workspace_id, pkg["id"])
    assert job_db.list_workspace_packages(workspace_id) == []


def test_rerun_resets_packed_flag(job_db: JobQueries, tmp_path: Path) -> None:
    settings = _create_settings(tmp_path, str(job_db.dsn_identity))
    service = make_service(job_db, settings, FakeObjectStorage())

    workspace_id = "pkg-ws-rerun"
    completed = _create_job(job_db, workspace_id, "Q500", status="completed")
    _write_artifact(completed, settings)

    service.package(workspace_id, [completed["id"]])
    assert job_db.get_job(completed["id"])["packed"] == 1

    job_db.mark_node_for_rerun(completed["id"], "extract_question", [])
    assert job_db.get_job(completed["id"])["packed"] == 0


def test_set_jobs_packed_chunks_bulk_update(job_db: JobQueries, monkeypatch) -> None:
    # #1348: with the batch cap raised to 20000, the packed UPDATE must chunk
    # its IN list by CHUNK_ROWS instead of one giant parameter list.
    from server.app.jobs.queries import job_bulk_sql
    from server.app.jobs.queries import workspace_packages as wp_queries

    real_id_chunks = job_bulk_sql.id_chunks
    chunk_sizes: list[int] = []

    def spy_id_chunks(ids):  # noqa: ANN001, ANN202 - test spy
        for chunk in real_id_chunks(ids):
            chunk_sizes.append(len(chunk))
            yield chunk

    monkeypatch.setattr(wp_queries, "id_chunks", spy_id_chunks)
    monkeypatch.setattr(job_bulk_sql, "CHUNK_ROWS", 2)

    jobs = [_create_job(job_db, "chunk-ws", f"Q60{index}") for index in range(5)]
    job_db.set_jobs_packed([job["id"] for job in jobs], packed=1)

    assert chunk_sizes == [2, 2, 1]
    assert [job_db.get_job(job["id"])["packed"] for job in jobs] == [1] * 5

    chunk_sizes.clear()
    job_db.set_jobs_packed([], packed=0)
    assert chunk_sizes == []
