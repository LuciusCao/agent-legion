"""Post-publication reconciliation for commit, rollback and superseded hits."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from server.app.services.node_memo_hit import MemoHit
from server.app.services.node_memo_reuse import node_memo_reuse_provenance

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MemoPublicationOutcome:
    kind: str
    metadata: dict[str, Any]
    cleanup_allowed: bool


def _publication_metadata(
    hit: MemoHit, event: str, target_job_id: str, reason: str
) -> dict[str, Any]:
    entry = hit.entry
    return {
        **hit.fingerprint.event_metadata(event, reason=reason),
        "entry_id": str(entry["id"]),
        "source_job_id": str(entry["source_job_id"]),
        "source_node_run_id": int(entry["source_node_run_id"]),
        "source_execution_generation": int(entry["source_execution_generation"]),
        "target_job_id": target_job_id,
        "attempt_worker_claim_count": 0,
        "attempt_sandbox_start_count": 0,
        "attempt_business_external_http_count": 0,
    }


def reconcile_memo_publication(
    job_db: Any,
    hit: MemoHit,
    *,
    target_job_id: str,
    expected_generation: int,
    hit_metadata: dict[str, Any],
    claim_rejected: bool = False,
) -> MemoPublicationOutcome:
    """Classify the two commit halves without deleting possible authority."""
    try:
        state = job_db.read_node_memo_publication(
            target_job_id, hit.fingerprint.node_key, list(hit.target_keys)
        )
    except Exception:
        # #204 broad-except audit: publication was already attempted and the
        # reconciliation read has an unbounded DB driver surface. Keep keys;
        # only an explicit claim rejection proves this attempt never published.
        logger.warning("node memo publication reconciliation unavailable", exc_info=True)
        return MemoPublicationOutcome(
            "publication_unknown",
            _publication_metadata(
                hit, "memo_cache_publication_unknown", target_job_id, "reconciliation_unavailable"
            ),
            cleanup_allowed=claim_rejected,
        )
    if state is not None:
        run = state.get("run")
        provenance = (
            node_memo_reuse_provenance(str(run.get("config_snapshot_json") or ""))
            if isinstance(run, dict)
            else None
        )
        committed = (
            state["node_status"] == "completed"
            and set(hit.target_keys).issubset(state["storage_keys"])
            and provenance is not None
            and str(provenance.get("entry_id") or "") == str(hit.entry["id"])
        )
        if committed:
            return MemoPublicationOutcome("hit", hit_metadata, cleanup_allowed=False)
    if claim_rejected:
        return MemoPublicationOutcome(
            "superseded",
            _publication_metadata(hit, "memo_cache_superseded", target_job_id, "claim_rejected"),
            cleanup_allowed=True,
        )
    if state is not None:
        if (
            int(state["execution_generation"]) == expected_generation
            and state["node_status"] in {"pending", "ready", "stale"}
            and not set(hit.target_keys).intersection(state["storage_keys"])
        ):
            return MemoPublicationOutcome(
                "retry",
                _publication_metadata(hit, "memo_cache_retry", target_job_id, "rolled_back"),
                cleanup_allowed=True,
            )
        if int(state["execution_generation"]) != expected_generation or state[
            "node_status"
        ] not in {"pending", "ready", "stale"}:
            return MemoPublicationOutcome(
                "superseded",
                _publication_metadata(hit, "memo_cache_superseded", target_job_id, "newer_state"),
                cleanup_allowed=False,
            )
    return MemoPublicationOutcome(
        "publication_unknown",
        _publication_metadata(
            hit, "memo_cache_publication_unknown", target_job_id, "indeterminate"
        ),
        cleanup_allowed=False,
    )
