"""Package-specific batch-operation parameters and control hooks (#120)."""

from __future__ import annotations

import json
from typing import Any


def retry_parameters(
    job_db: Any,
    *,
    retry_of: str | None,
    operation_id: str,
    job_ids: list[str],
    params: dict[str, Any],
    created_by: str,
) -> dict[str, Any]:
    if retry_of is None:
        return params
    original = job_db.get_job_batch_operation(retry_of)
    if original is None:
        raise ValueError("package retry source operation not found")
    original_params = json.loads(str(original["target_spec_json"])).get("params") or {}
    package_id = original_params.get("package_id")
    if package_id is None:
        raise ValueError("package retry source has no immutable package")
    return {
        **params,
        "package_id": None,
        "retry_of_package_id": package_id,
        "retry_job_ids": job_ids,
        "batch_operation_id": operation_id,
        "created_by": created_by,
    }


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


def control_package_id(job_db: Any, operation: dict[str, Any]) -> int | None:
    try:
        payload = json.loads(str(operation["target_spec_json"]))
    except json.JSONDecodeError:
        return None
    params = payload.get("params") or {}
    if params.get("package_id") is not None:
        return int(params["package_id"])
    package = job_db.get_release_package_by_idempotency(
        str(operation["workspace_id"]), f"batch-retry:{operation['id']}"
    )
    return int(package["id"]) if package is not None else None


def cancel_package_operation(executors: Any, operation: dict[str, Any]) -> None:
    package_id = control_package_id(executors.packages.job_db, operation)
    if package_id is not None:
        executors.packages.cancel_operation(str(operation["workspace_id"]), package_id)


def fail_package_operation(executors: Any, operation: dict[str, Any], message: str) -> None:
    if operation["kind"] != "package":
        return
    package_id = control_package_id(executors.packages.job_db, operation)
    if package_id is not None:
        executors.packages.fail_operation(
            str(operation["workspace_id"]), package_id, message[:1000]
        )
