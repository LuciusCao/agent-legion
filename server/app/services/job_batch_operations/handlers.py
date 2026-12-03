"""Per-kind chunk execution for the batch-ops feeder (#946).

Every kind executes through the same service entry points as the sync path.
Package chunks build only the frozen package jobs; completion finalizes that
package without resolving jobs, manifests or artifact versions again.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, cast

from server.app.jobs import JobQueries
from server.app.jobs.queries.job_batch_operations import KIND_DELETE
from server.app.services import approval_batch, job_workflow_upgrade_batch
from server.app.services.job_batch_operations.packages import operation_package_id
from server.app.services.job_rerun import batch_ops as rerun_batch_ops
from server.app.services.legacy_package_operations import check_legacy_package_eligibility


@dataclass
class BatchOpsExecutors:
    """The per-kind services (the JobServices bundle members + packages)."""

    rerun: Any  # JobRerunService
    deletion: Any  # JobDeletionService
    execution: Any  # JobExecutionService
    pause: Any  # JobPauseService
    upgrade: Any  # JobWorkflowUpgradeService
    packages: Any  # JobPackageService
    approvals: Any  # ApprovalDecisionService


def run_chunk(
    executors: BatchOpsExecutors,
    workspace_id: str,
    kind: str,
    ids: list[str],
    params: dict[str, Any],
) -> list[dict[str, Any]]:
    """Execute one chunk; results align with ``ids`` (see feeder._map_results)."""
    if kind == "rerun":
        return [
            dict(result)
            for result in executors.rerun.batch_rerun(
                workspace_id,
                ids,
                params.get("node_key"),
                from_failed_node=bool(params.get("from_failed_node")),
            )
        ]
    if kind == "rerun_by_failure":
        return [
            dict(result)
            for result in executors.rerun.rerun_by_failure_category(
                workspace_id,
                str(params["category"]),
                strategy=str(params.get("strategy") or "auto"),
                job_ids=ids,
                from_node_key=params.get("from_node_key"),
            )
        ]
    if kind == KIND_DELETE:
        return [
            dict(result)
            for result in rerun_batch_ops.batch_delete(executors.deletion, workspace_id, ids)
        ]
    if kind == "run_to":
        return [
            dict(result)
            for result in rerun_batch_ops.batch_run_to(
                executors.execution,
                workspace_id,
                ids,
                str(params["target_node_key"]),
                params.get("start_node_key"),
            )
        ]
    if kind == "pause":
        return [
            dict(result)
            for result in executors.pause.batch_pause(
                workspace_id,
                ids,
                params.get("reason"),
                operator=str(params.get("operator") or ""),
            )
        ]
    if kind == "resume":
        return [dict(result) for result in executors.pause.batch_resume(workspace_id, ids)]
    if kind == "upgrade_workflow":
        return [
            dict(result)
            for result in job_workflow_upgrade_batch.batch_upgrade(
                executors.upgrade, workspace_id, ids, mode=str(params.get("mode") or "clean")
            )
        ]
    if kind == "package":
        if not params:
            results, _eligible = check_legacy_package_eligibility(
                executors.packages, workspace_id, ids
            )
            return [dict(result) for result in results]
        package_id = operation_package_id(executors, workspace_id, ids, params)
        return cast(
            list[dict[str, Any]],
            executors.packages.build_operation_chunk(workspace_id, package_id, ids),
        )
    if kind == "clear_packed":
        return [
            dict(result)
            for result in executors.packages.clear_packed_status(workspace_id, job_ids=ids)
        ]
    if kind in ("approve", "reject"):
        return [
            dict(result)
            for result in approval_batch.batch_decide(
                executors.approvals,
                workspace_id,
                ids,
                verdict="approved" if kind == "approve" else "rejected",
                note=str(params.get("note") or ""),
                decided_by=str(params.get("decided_by") or ""),
                batch_id=str(params["batch_id"]),
                batch_selection=str(params["batch_selection"]),
            )
        ]
    raise ValueError(f"unknown batch operation kind: {kind!r}")


def run_completion(
    executors: BatchOpsExecutors,
    job_db: JobQueries,
    workspace_id: str,
    kind: str,
    op_id: str,
) -> dict[str, Any] | None:
    """Finalize the already-frozen package; never re-read live eligibility."""
    if kind != "package":
        return None
    operation = job_db.get_job_batch_operation(op_id)
    if operation is None:
        raise ValueError("package batch operation disappeared before completion")
    payload = json.loads(str(operation["target_spec_json"]))
    params = payload.get("params") or {}
    package_id = operation_package_id(
        executors, workspace_id, list(payload.get("job_ids") or []), params
    )
    return cast(dict[str, Any], executors.packages.complete_operation(workspace_id, package_id))
