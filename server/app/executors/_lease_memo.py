"""Successful-finish node memo store inside the existing job-mutation gate."""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from server.app.jobs.queries.node_memo import NodeMemoQueriesMixin
from server.app.jobs.queries.node_memo_execution import NodeMemoExecutionQueriesMixin
from server.app.services.node_memo import (
    frozen_node_memo_config,
    memo_node_from_job,
    quality_replay_pins,
)
from server.app.services.node_memo_fingerprint import (
    build_fingerprint,
    declared_input_names,
    normalize_input_refs,
)
from server.app.services.node_memo_reuse import node_memo_reuse_provenance
from server.app.services.node_memo_support import memo_support
from server.app.services.node_memo_support_connection import invalid_public_connection_fields

logger = logging.getLogger(__name__)
_SAVEPOINT = "node_memo_store"


def _unsupported(lease: Any, reason: str) -> None:
    logger.info(
        "memo_cache_unsupported",
        extra={
            "event_metadata": {
                "event": "memo_cache_unsupported",
                "workspace_id": str(lease["workspace_id"]),
                "node_key": str(lease["node_key"]),
                "reason": reason,
            }
        },
    )


def _store(conn: Any, lease: Any, node_run: Any, result: Any, node: Any) -> None:
    workspace_id = str(lease["workspace_id"])
    job_id = str(lease["job_id"])
    node_key = str(lease["node_key"])
    if quality_replay_pins(NodeMemoExecutionQueriesMixin.read_node_memo_run_pins_tx(conn, job_id)):
        return _unsupported(lease, "quality_replay")
    supported, reason, effective_config = frozen_node_memo_config(
        str(node_run["config_snapshot_json"] or "")
    )
    if not supported:
        return _unsupported(lease, reason)
    code_hash = str(node_run["agent_definition_hash"] or "")
    code_text = NodeMemoExecutionQueriesMixin.read_node_memo_code_text_tx(
        conn, workspace_id, workspace_id, node_key, code_hash
    )
    if code_text is None or hashlib.sha256(code_text.encode("utf-8")).hexdigest() != code_hash:
        return _unsupported(lease, "code_identity_unavailable")
    connection = effective_config.get("connection")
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
        return _unsupported(lease, support.reason)
    try:
        expected_inputs = declared_input_names(node.inputs)
        normalized_refs = normalize_input_refs(result.node_memo_input_refs)
        expected_outputs = declared_input_names(node.outputs)
        produced = declared_input_names(result.produced_artifacts)
    except ValueError:
        return _unsupported(lease, "input_identity_invalid")
    if tuple(item["name"] for item in normalized_refs) != expected_inputs:
        return _unsupported(lease, "input_identity_missing")
    if produced != expected_outputs or len(result.produced_artifacts) != len(produced):
        return _unsupported(lease, "outputs_unproven")
    fingerprint = build_fingerprint(
        workspace_id=workspace_id,
        node_key=node_key,
        code_hash=code_hash,
        input_refs=result.node_memo_input_refs,
        effective_config=effective_config,
        declared_inputs=node.inputs,
        expected_outputs=node.outputs,
        capability=node.capability,
    )
    objects = NodeMemoExecutionQueriesMixin.list_node_memo_authority_objects_tx(
        conn, job_id, node_key, list(expected_outputs)
    )
    if len(objects) != len(expected_outputs) or {row["name"] for row in objects} != set(
        expected_outputs
    ):
        return _unsupported(lease, "authority_incomplete")
    started_at = node_run["started_at"]
    if started_at is None or any(
        row["uploaded_at"] is None or row["uploaded_at"] < started_at for row in objects
    ):
        return _unsupported(lease, "authority_stale")
    entry = NodeMemoQueriesMixin.create_node_memo_entry_tx(
        conn,
        workspace_id=workspace_id,
        node_key=node_key,
        fingerprint_version=fingerprint.fingerprint_version,
        fingerprint_hash=fingerprint.fingerprint_hash,
        code_hash=fingerprint.code_hash,
        input_hash=fingerprint.input_hash,
        effective_config_hash=fingerprint.effective_config_hash,
        source_job_id=job_id,
        source_node_run_id=int(lease["node_run_id"]),
        source_execution_generation=int(lease["execution_generation"]),
        objects=objects,
    )
    logger.info(
        "memo_cache_store",
        extra={
            "event_metadata": {
                **fingerprint.event_metadata("memo_cache_store"),
                "entry_id": str(entry["id"]),
                "source_job_id": job_id,
                "source_node_run_id": int(lease["node_run_id"]),
                "source_execution_generation": int(lease["execution_generation"]),
            }
        },
    )


def store_completed_node_memo(conn: Any, lease: Any, node_run: Any, result: Any) -> None:
    """Store one successful result; every store failure is isolated by SAVEPOINT."""
    if result.status != "completed" or node_run is None:
        return
    if node_memo_reuse_provenance(str(node_run["config_snapshot_json"] or "")) is not None:
        return
    node = memo_node_from_job(node_run, str(lease["node_key"]))
    if node is None:
        return
    conn.execute(f"savepoint {_SAVEPOINT}")
    try:
        _store(conn, lease, node_run, result, node)
    except Exception as exc:
        # #204 broad-except audit: memo preparation/persistence is an optional
        # post-success side effect spanning DB driver and validation failures.
        # Rolling back to this savepoint removes any partial entry/refs while
        # preserving the already-written successful run/node transition. If the
        # connection itself cannot roll back, that error must propagate because
        # the finish transaction can no longer commit safely.
        conn.execute(f"rollback to savepoint {_SAVEPOINT}")
        conn.execute(f"release savepoint {_SAVEPOINT}")
        logger.warning(
            "memo_cache_store_failed",
            extra={
                "event_metadata": {
                    "event": "memo_cache_store_failed",
                    "workspace_id": str(lease["workspace_id"]),
                    "node_key": str(lease["node_key"]),
                    "reason": type(exc).__name__,
                }
            },
            exc_info=True,
        )
        return
    conn.execute(f"release savepoint {_SAVEPOINT}")
