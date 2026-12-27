"""Pre-dispatch exact memo lookup shared by local and Worker-eligible code.

Run identity and quality_replay_pins are checked before the force early
return. Pre-publication defer leaves the target pending with zero Worker
claim, sandbox, business HTTP/token and memo-entry mutation. Hit publishes
through the lease transaction; reconciliation separates committed, rollback,
superseded and still-unknown outcomes before any target-key compensation.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from server.app.config_schema import manifest_safe_config
from server.app.executors.models import LeaseClaimRequest, MemoHitTargetUnavailable
from server.app.services.job_errors import JobServiceError
from server.app.services.node_config import dispatch_config_resolution
from server.app.services.node_execution_config import (
    merge_reserved_execution_schema,
    node_config_reserved_defaults,
)
from server.app.services.node_memo import attach_node_memo_audit, quality_replay_pins
from server.app.services.node_memo_config import resolve_versioned_node_config
from server.app.services.node_memo_copy import discard_memo_copied_objects
from server.app.services.node_memo_fingerprint import (
    NodeMemoFingerprint,
    build_fingerprint,
    declared_input_names,
    normalize_input_refs,
)
from server.app.services.node_memo_hit import MemoHitDecision, lookup_and_copy_node_memo
from server.app.services.node_memo_inputs import stage_node_memo_inputs
from server.app.services.node_memo_publication import reconcile_memo_publication
from server.app.services.node_memo_reuse import attach_node_memo_hit_audit
from server.app.services.node_memo_support import memo_support
from server.app.services.node_memo_support_connection import invalid_public_connection_fields
from server.app.services.runtime_reserved_config import run_audit_json
from server.app.services.vault import VaultError
from server.app.workflow_worker.agent_claim import cached_run_payload, fail_node_config
from server.app.workflow_worker.code_dispatch import resolve_code_node_dispatch
from server.app.workflow_worker.memo_events import defer_metadata as _defer_metadata
from server.app.workflow_worker.memo_events import log_memo_decision as _log_decision
from server.app.workflows.definition import WorkflowNode

if TYPE_CHECKING:
    from server.app.workflow_worker.thread import WorkflowWorkerThread

logger = logging.getLogger(__name__)


def _fingerprint(
    node: WorkflowNode,
    workspace_id: str,
    code_text: str,
    input_refs: tuple[tuple[str, str], ...],
    effective_config: Mapping[str, Any],
) -> NodeMemoFingerprint:
    return build_fingerprint(
        workspace_id=workspace_id,
        node_key=node.key,
        code_hash=hashlib.sha256(code_text.encode("utf-8")).hexdigest(),
        input_refs=input_refs,
        effective_config=effective_config,
        declared_inputs=node.inputs,
        expected_outputs=node.outputs,
        capability=node.capability,
    )


def try_reuse_code_memo(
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
    """True = hit completed or defer; False = execute through the legacy path."""
    workspace_id = str(workspace["id"])
    job_id = str(job["id"])
    if not node.memoize:
        return False
    try:
        run_id = str(job.get("run_id") or "")
        if run_id:
            run = worker.job_db.get_run(run_id)
            if run is None:
                _log_decision(
                    MemoHitDecision(
                        "defer",
                        _defer_metadata(workspace_id, node.key, "run_identity_unavailable"),
                    )
                )
                return True
            if quality_replay_pins(run.get("frozen_pins_json")):
                return False
        if force_recompute:
            return False
        run_payload = cached_run_payload(worker, job)
        if isinstance(run_payload, Mapping) and "quality_replay" in run_payload:
            return False
        schema = merge_reserved_execution_schema(node.config_schema)
        effective, decided = dispatch_config_resolution(
            schema,
            node,
            workflow_key,
            workspace,
            run_payload,
            node_config_reserved_defaults(node.config),
        )
        snapshot_json = run_audit_json(manifest_safe_config(schema, effective), decided)
        prepared = resolve_versioned_node_config(
            worker.job_db,
            worker.settings.config,
            node=node,
            config_schema=schema,
            effective_config=effective,
            workspace_id=workspace_id,
        )
        snapshot_json = attach_node_memo_audit(snapshot_json, prepared.audit)
        code_text = resolve_code_node_dispatch(
            worker, workspace_id, workflow_key, node, run_payload, job.get("node_code_pins")
        )
    except (ValueError, VaultError, JobServiceError, OSError) as exc:
        return fail_node_config(
            worker,
            workspace_id,
            job,
            workflow_key,
            node,
            log_path,
            str(exc),
            execution_generation=execution_generation,
        )
    except Exception:
        # #204 broad-except audit: pre-dispatch DB/vault/adapter availability is
        # indeterminate. Never turn it into a miss or start real execution.
        logger.warning(
            "memo_cache_defer",
            extra={
                "event_metadata": _defer_metadata(workspace_id, node.key, "identity_unavailable")
            },
            exc_info=True,
        )
        return True
    if not prepared.audit.get("supported"):
        return False
    document = prepared.audit.get("effective_config")
    if not isinstance(document, Mapping):
        return False
    connection = document.get("connection")
    support = memo_support(
        node,
        code_text,
        connection_key=str(connection.get("key") or "") if isinstance(connection, dict) else "",
        connection_identity_complete=isinstance(connection, dict),
        invalid_public_fields=(
            invalid_public_connection_fields(connection.get("config") or {})
            if isinstance(connection, dict)
            else frozenset()
        ),
    )
    if not support.supported:
        return False

    staged = None
    try:
        staged = stage_node_memo_inputs(job_dir, inputs)
        normalized = normalize_input_refs(staged.refs)
        if tuple(item["name"] for item in normalized) != declared_input_names(node.inputs):
            _log_decision(
                MemoHitDecision(
                    "defer", _defer_metadata(workspace_id, node.key, "input_identity_incomplete")
                )
            )
            return True
        fingerprint = _fingerprint(node, workspace_id, code_text, staged.refs, document)
    except Exception:
        # #204 broad-except audit: an unreadable or unstable input/fingerprint
        # cannot prove a miss. The temporary view is removed in finally.
        logger.warning(
            "memo_cache_defer",
            extra={"event_metadata": _defer_metadata(workspace_id, node.key, "input_unavailable")},
            exc_info=True,
        )
        return True
    finally:
        if staged is not None:
            staged.close()

    decision = lookup_and_copy_node_memo(
        worker.job_db,
        worker.artifact_object_store,
        fingerprint,
        target_job_id=job_id,
        expected_outputs=tuple(node.outputs),
    )
    if decision.kind != "hit" or decision.hit is None:
        _log_decision(decision)
        return decision.kind == "defer"
    hit = decision.hit
    storage = (
        worker.artifact_object_store.storage if worker.artifact_object_store is not None else None
    )
    if storage is None:
        _log_decision(
            MemoHitDecision("defer", _defer_metadata(workspace_id, node.key, "storage_unavailable"))
        )
        return True
    try:
        snapshot_json = attach_node_memo_hit_audit(snapshot_json, fingerprint, hit.entry)
        completed = worker.leases.complete_memo_hit(
            LeaseClaimRequest(
                executor_id=executor_id,
                global_capacity=worker.settings.executor_runtime.code_capacity,
                workspace_id=workspace_id,
                job_id=job_id,
                workflow_key=workflow_key,
                node_key=node.key,
                capability=node.capability,
                local_node_limit=local_node_limit,
                lease_ttl_seconds=worker.settings.executor_runtime.lease_ttl_seconds,
                log_path=str(log_path),
                execution_mode=control_snapshot.get("execution_mode", "full")
                if control_snapshot
                else "full",
                target_node_key=control_snapshot.get("target_node_key")
                if control_snapshot
                else None,
                allowed_node_keys=tuple(sorted(allowed_node_keys)) if allowed_node_keys else (),
                config_snapshot_json=snapshot_json,
                agent_definition_hash=hashlib.sha256(code_text.encode("utf-8")).hexdigest(),
                execution_generation=execution_generation,
                memo_hit=True,
                memo_target_etags=hit.target_etags,
            ),
            hit.rows,
            storage,
        )
        if completed:
            _log_decision(decision)
            return True
        outcome = reconcile_memo_publication(
            worker.job_db,
            hit,
            target_job_id=job_id,
            expected_generation=execution_generation,
            hit_metadata=dict(decision.metadata),
            claim_rejected=True,
        )
    except MemoHitTargetUnavailable:
        discard_memo_copied_objects(storage, hit.target_keys)
        _log_decision(
            MemoHitDecision(
                "defer", _defer_metadata(workspace_id, node.key, "target_revalidation_failed")
            )
        )
        return True
    except Exception:
        # #204 broad-except audit: a failed/unknown DB publication never falls
        # back to execution. Reconcile before any compensation: committed hits
        # stop, certain rollbacks use fresh keys later, and unknown keeps keys.
        logger.warning("node memo hit publication unavailable", exc_info=True)
        outcome = reconcile_memo_publication(
            worker.job_db,
            hit,
            target_job_id=job_id,
            expected_generation=execution_generation,
            hit_metadata=dict(decision.metadata),
        )
    if outcome.cleanup_allowed:
        discard_memo_copied_objects(storage, hit.target_keys)
    _log_decision(MemoHitDecision(outcome.kind, outcome.metadata))
    return True
