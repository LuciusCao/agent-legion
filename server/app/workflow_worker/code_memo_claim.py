"""Memo-first routing for a non-sharded code candidate."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from server.app.workflow_worker.code_claim import try_claim_code_worker_node
from server.app.workflow_worker.memo_dispatch import try_reuse_code_memo
from server.app.workflows.definition import WorkflowNode

if TYPE_CHECKING:
    from server.app.workflow_worker.thread import WorkflowWorkerThread


def try_claim_code_memo_or_worker(
    worker: WorkflowWorkerThread,
    workspace: dict[str, Any],
    job: dict[str, Any],
    node: WorkflowNode,
    job_dir: Path,
    log_path: Path,
    inputs: tuple[str, ...],
    workflow_key: str,
    executor_id: str,
    local_node_limit: int | None,
    control_snapshot: dict[str, Any] | None,
    allowed_node_keys: frozenset[str] | None,
    *,
    execution_generation: int,
    force_recompute: bool,
) -> bool:
    dispatch = worker.code_dispatch
    if (
        node.memoize
        and not force_recompute
        and dispatch is not None
        and (
            dispatch.is_in_flight(str(job["id"]), node.key)
            or dispatch.broker.has_active_request(str(job["id"]), node.key)
        )
    ):
        return True
    if try_reuse_code_memo(
        worker,
        workspace,
        job,
        node,
        job_dir,
        log_path,
        inputs,
        workflow_key,
        executor_id,
        local_node_limit,
        control_snapshot,
        allowed_node_keys,
        execution_generation=execution_generation,
        force_recompute=force_recompute,
    ):
        return True
    return try_claim_code_worker_node(
        worker,
        workspace,
        job,
        node,
        job_dir,
        log_path,
        inputs,
        workflow_key,
        execution_generation=execution_generation,
    )
