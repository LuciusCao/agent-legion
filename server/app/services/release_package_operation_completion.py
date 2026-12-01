"""Linearize package finalization and operation completion (#120)."""

from __future__ import annotations

import json
from typing import Any

from server.app.jobs import JobQueries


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


def run_completion(
    executors: Any, job_db: JobQueries, workspace_id: str, kind: str, op_id: str, *args: Any
) -> tuple[dict[str, Any] | None, dict[str, Any], dict[str, Any] | None]:
    """Finalize the last chunk and advance under the per-package lock."""
    end, output, chunk_errors, payload, spec_changed, items_total = args
    operation = job_db.get_job_batch_operation(op_id)
    if operation is None:
        raise ValueError("package batch operation disappeared before completion")
    package_id = control_package_id(job_db, operation)
    done = end >= items_total and (
        payload.get("stream") is None or payload["stream"]["next_cursor"] is None
    )
    with executors.packages.builder.package_lock(workspace_id, package_id):
        if output is None and kind == "package":
            if existing := json.loads(str(operation["output_json"] or "{}")):
                output = existing
            elif done and operation["status"] == "running":
                params = json.loads(str(operation["target_spec_json"])).get("params") or {}
                package_id = operation_package_id(
                    executors, workspace_id, list(payload.get("job_ids") or []), params
                )
                output = executors.packages.complete_operation(workspace_id, package_id)
        if (
            done
            and kind == "package"
            and operation["status"] != "cancelled"
            and package_id is not None
        ):
            job_db.sync_release_package_operation_results(package_id)
        error_message = "; ".join(
            f"chunk {error['chunk_start']}: {error['error']}" for error in chunk_errors[-5:]
        )[:1000]
        bookkeeping: dict[str, Any] = {
            "next_index": end,
            "counts": job_db.count_job_batch_operation_results(op_id),
            "chunk_errors": chunk_errors,
            "error_message": error_message,
            "output": output,
            "target_spec": payload if spec_changed else None,
            "items_total": items_total,
        }
        advanced = job_db.advance_job_batch_operation(op_id, **bookkeeping, done=done)
    return output, bookkeeping, advanced
