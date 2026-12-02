"""Compatibility for package operations queued before immutable packages (#120)."""

from __future__ import annotations

from typing import Any

from server.app.services.workspace_package_artifacts import workspace_artifact_names
from server.app.services.workspace_package_contracts import JobPackageItemResult
from server.app.services.workspace_package_create import (
    WORKSPACE_PACKAGE_FILES,
    create_workspace_package,
)
from server.app.storage_paths import make_data_relative


def operation_package_id(
    executors: Any, workspace_id: str, ids: list[str], params: dict[str, Any]
) -> int:
    if params.get("package_id") is not None:
        return int(params["package_id"])
    operation_id = str(params["batch_operation_id"])
    accepted = executors.packages.intake.accept_retry(
        workspace_id,
        int(params["retry_of_package_id"]),
        job_ids=list(params.get("retry_job_ids") or ids),
        idempotency_key=f"batch-retry:{operation_id}",
        created_by=str(params.get("created_by") or "user:batch-retry"),
    )
    package_id = int(accepted["package"]["id"])
    executors.packages.job_db.set_release_package_operation(package_id, operation_id)
    return package_id


def _result(
    job_id: str, status: str, reason_code: str | None = None, message: str | None = None
) -> JobPackageItemResult:
    return {
        "job_id": job_id,
        "status": status,
        "reason_code": reason_code,
        "message": message,
    }


def check_legacy_package_eligibility(
    packages: Any, workspace_id: str, ids: list[str]
) -> tuple[list[JobPackageItemResult], list[dict[str, Any]]]:
    results: list[JobPackageItemResult] = []
    eligible_jobs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for job_id in ids:
        normalized = job_id.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        job = packages.job_db.get_job(normalized)
        if job is None or job["workspace_id"] != workspace_id:
            results.append(_result(normalized, "failed", "not_found", "Job not found"))
            continue
        if job.get("status") != "completed":
            results.append(_result(normalized, "failed", "not_completed", "Job is not completed"))
            continue
        eligible_jobs.append(job)
        results.append(_result(normalized, "succeeded"))
    return results, eligible_jobs


def package_legacy_eligible_jobs(
    packages: Any, workspace_id: str, eligible_jobs: list[dict[str, Any]]
) -> dict[str, Any]:
    if not eligible_jobs:
        return {}
    settings = packages.settings
    job_db = packages.job_db
    workspace_packages_dir = settings.packages_dir / f"workspace-{workspace_id}"
    workspace_packages_dir.mkdir(parents=True, exist_ok=True)
    artifact_names = workspace_artifact_names(
        job_db,
        workspace_id,
        {str(job.get("workflow_key", "") or workspace_id) for job in eligible_jobs},
        set(WORKSPACE_PACKAGE_FILES),
    )
    package_path, count = create_workspace_package(
        eligible_jobs,
        workspace_packages_dir,
        settings.jobs_dir,
        artifact_names=artifact_names,
        object_store=packages.object_store,
    )
    package_filename = package_path.name
    relative_path = make_data_relative(package_path, settings.data_dir)
    job_db.insert_workspace_package(
        workspace_id,
        relative_path,
        name=f"批次 ({count}个任务)",
        job_count=count,
        size_bytes=package_path.stat().st_size,
    )
    job_db.set_jobs_packed([job["id"] for job in eligible_jobs], packed=1)
    return {
        "package_filename": package_filename,
        "download_url": f"/api/workspaces/{workspace_id}/packages/{package_filename}",
    }


def complete_legacy_operation(
    executors: Any, job_db: Any, workspace_id: str, operation_id: str
) -> dict[str, Any]:
    eligible_ids = job_db.list_job_batch_operation_succeeded_job_ids(operation_id)
    if not eligible_ids:
        return {}
    jobs_by_id = {
        str(job["id"]): job for job in job_db.list_jobs_by_ids(workspace_id, eligible_ids)
    }
    eligible_jobs = [
        jobs_by_id[job_id]
        for job_id in eligible_ids
        if job_id in jobs_by_id and jobs_by_id[job_id].get("status") == "completed"
    ]
    return package_legacy_eligible_jobs(executors.packages, workspace_id, eligible_jobs)
