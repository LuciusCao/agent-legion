"""Structured, secret-safe event metadata for memo dispatch outcomes."""

from __future__ import annotations

import logging
from functools import partial
from typing import Any

from server.app.services.node_memo_events import persist_node_memo_event
from server.app.services.node_memo_hit import MemoHitDecision

logger = logging.getLogger(__name__)


def defer_metadata(workspace_id: str, node_key: str, reason: str) -> dict[str, Any]:
    return {
        "event": "memo_cache_defer",
        "workspace_id": workspace_id,
        "node_key": node_key,
        "reason": reason,
        "node_execution_started": False,
        "worker_claim_count": 0,
        "sandbox_start_count": 0,
        "business_external_http_count": 0,
        "cache_write_attempted": False,
    }


def log_memo_decision(
    decision: MemoHitDecision,
    *,
    job_db: Any = None,
    job_id: str = "",
    generation: int | None = None,
    exc_info: bool = False,
) -> None:
    metadata = dict(decision.metadata)
    if decision.kind in {"miss", "defer", "publication_unknown"}:
        metadata.setdefault("node_execution_started", False)
        metadata.setdefault("worker_claim_count", 0)
        metadata.setdefault("sandbox_start_count", 0)
        metadata.setdefault("business_external_http_count", 0)
        metadata.setdefault("cache_write_attempted", False)
    if decision.kind in {"defer", "publication_unknown"}:
        logger.warning(
            str(metadata["event"]), extra={"event_metadata": metadata}, exc_info=exc_info
        )
    else:
        logger.info(str(metadata["event"]), extra={"event_metadata": metadata}, exc_info=exc_info)
    if job_db is not None and job_id and generation is not None:
        persist_node_memo_event(job_db, metadata, job_id=job_id, execution_generation=generation)


def memo_decision_logger(job_db: Any, job_id: str, execution_generation: int):
    return partial(
        log_memo_decision,
        job_db=job_db,
        job_id=job_id,
        generation=execution_generation,
    )
