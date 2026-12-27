"""Best-effort persistence of allowlisted operational memo events.

This history never participates in scheduling or cache authority. Independent
writes degrade to the existing logger only; a transaction rider uses its own
savepoint so a normal event-write error cannot undo the node's real completion.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping
from typing import Any

from server.app.jobs.queries.job_node_memo_events import JobNodeMemoEventQueriesMixin

logger = logging.getLogger(__name__)

_PERSISTED_EVENTS = frozenset(
    {
        "memo_cache_miss",
        "memo_cache_defer",
        "memo_cache_publication_unknown",
        "memo_cache_store_failed",
    }
)
_COUNTERS = ("worker_claim_count", "sandbox_start_count", "business_external_http_count")
_SAVEPOINT = "node_memo_operational_event"
_HASH = re.compile(r"[0-9a-f]{64}")


def _optional_bool(value: Any) -> bool | None:
    if value is None or isinstance(value, bool):
        return value
    raise ValueError("memo event boolean metadata must be boolean or null")


def _optional_count(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("memo event counters must be non-negative integers or null")
    return value


def _prepare(
    metadata: Mapping[str, Any], job_id: str, generation: int, node_run_id: int | None
) -> dict[str, Any]:
    workspace_id = str(metadata.get("workspace_id") or "")
    node_key = str(metadata.get("node_key") or "")
    reason = metadata.get("reason") or ""
    if not workspace_id or not job_id or not node_key:
        raise ValueError("memo event workspace, job and node identities are required")
    if not isinstance(reason, str) or len(reason) > 128:
        raise ValueError("memo event reason must be bounded text")
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
        raise ValueError("memo event generation must be a non-negative integer")
    if node_run_id is not None and (
        isinstance(node_run_id, bool) or not isinstance(node_run_id, int) or node_run_id < 1
    ):
        raise ValueError("memo event run identity must be positive or null")
    fingerprint_version = metadata.get("fingerprint_version")
    if fingerprint_version is not None and (
        isinstance(fingerprint_version, bool)
        or not isinstance(fingerprint_version, int)
        or fingerprint_version < 1
    ):
        raise ValueError("memo event fingerprint version must be positive or null")
    fingerprint_hash = metadata.get("fingerprint_hash")
    if fingerprint_hash is not None and (
        not isinstance(fingerprint_hash, str) or _HASH.fullmatch(fingerprint_hash) is None
    ):
        raise ValueError("memo event fingerprint hash must be a lowercase SHA-256 or null")
    prepared = {
        "workspace_id": workspace_id,
        "job_id": job_id,
        "node_key": node_key,
        "execution_generation": generation,
        "node_run_id": node_run_id,
        "event": str(metadata["event"]),
        "reason": reason,
        "fingerprint_version": fingerprint_version,
        "fingerprint_hash": fingerprint_hash,
        "node_execution_started": _optional_bool(metadata.get("node_execution_started")),
        "cache_write_attempted": _optional_bool(metadata.get("cache_write_attempted")),
    }
    for counter in _COUNTERS:
        prepared[counter] = _optional_count(metadata.get(counter))
    identity = json.dumps(prepared, sort_keys=True, separators=(",", ":"))
    return {"id": hashlib.sha256(identity.encode()).hexdigest(), **prepared}


def _prepared_event(
    metadata: Mapping[str, Any], job_id: str, generation: int, node_run_id: int | None
) -> dict[str, Any] | None:
    if metadata.get("event") not in _PERSISTED_EVENTS:
        return None
    try:
        return _prepare(metadata, job_id, generation, node_run_id)
    except (TypeError, ValueError):
        logger.warning("node memo operational event metadata rejected", exc_info=True)
        return None


def persist_node_memo_event(
    job_db: Any,
    metadata: Mapping[str, Any],
    *,
    job_id: str,
    execution_generation: int,
    node_run_id: int | None = None,
) -> bool:
    event = _prepared_event(metadata, job_id, execution_generation, node_run_id)
    if event is None:
        return False
    try:
        return job_db.record_node_memo_event(event) is not None
    except Exception:
        # #204 broad-except audit: this optional operational-history write
        # crosses the DB driver surface. The existing logger still carries
        # the event, and returning False cannot authorize real execution,
        # alter a Job/Node status or count as a memo cache write.
        logger.exception("node memo operational event persistence failed")
        return False


def persist_node_memo_event_tx(
    conn: Any,
    metadata: Mapping[str, Any],
    *,
    job_id: str,
    execution_generation: int,
    node_run_id: int | None = None,
) -> bool:
    event = _prepared_event(metadata, job_id, execution_generation, node_run_id)
    if event is None:
        return False
    conn.execute(f"savepoint {_SAVEPOINT}")
    try:
        row = JobNodeMemoEventQueriesMixin.record_node_memo_event_tx(conn, event)
    except Exception:
        # #204 broad-except audit: rollback only this optional history write.
        # A failed rollback itself must propagate because the surrounding finish
        # transaction is no longer safely usable; ordinary validation/driver
        # errors otherwise preserve the already-prepared successful completion.
        conn.execute(f"rollback to savepoint {_SAVEPOINT}")
        conn.execute(f"release savepoint {_SAVEPOINT}")
        logger.exception("node memo transactional event persistence failed")
        return False
    conn.execute(f"release savepoint {_SAVEPOINT}")
    return row is not None


def record_node_memo_store_failure(lease: Any, error: Exception, conn: Any) -> None:
    metadata = {
        "event": "memo_cache_store_failed",
        "workspace_id": str(lease["workspace_id"]),
        "node_key": str(lease["node_key"]),
        "reason": type(error).__name__,
        "node_execution_started": True,
        "cache_write_attempted": True,
    }
    logger.warning("memo_cache_store_failed", extra={"event_metadata": metadata}, exc_info=True)
    persist_node_memo_event_tx(
        conn,
        metadata,
        job_id=str(lease["job_id"]),
        execution_generation=int(lease["execution_generation"]),
        node_run_id=int(lease["node_run_id"]),
    )
