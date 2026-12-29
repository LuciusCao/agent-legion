"""Secret-safe hit provenance and reset-generation force intent.

Force markers survive local/remote claim and technical recovery/requeue. Only
a real terminal finish or a later ordinary reset clears them; a crashed forced
attempt must never become an ordinary cache lookup on retry.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from server.app.services.node_memo_fingerprint import (
    MEMO_AUDIT_KEY,
    MEMO_AUDIT_VERSION,
    NodeMemoFingerprint,
)

MEMO_FORCE_RECOMPUTE_REASON = "node_memo:force_recompute"


def memo_force_recompute(row: Mapping[str, Any]) -> bool:
    return MEMO_FORCE_RECOMPUTE_REASON in str(row.get("stale_reason") or "")


def memo_rerun_stale_reasons(force_recompute: bool) -> tuple[str, str]:
    if not force_recompute:
        return "", "upstream rerun"
    return MEMO_FORCE_RECOMPUTE_REASON, f"upstream rerun; {MEMO_FORCE_RECOMPUTE_REASON}"


def attach_node_memo_hit_audit(
    snapshot_json: str,
    fingerprint: NodeMemoFingerprint,
    entry: Mapping[str, Any],
) -> str:
    snapshot = json.loads(snapshot_json or "{}")
    audit = snapshot.get(MEMO_AUDIT_KEY) if isinstance(snapshot, dict) else None
    if (
        not isinstance(audit, Mapping)
        or audit.get("version") != MEMO_AUDIT_VERSION
        or audit.get("supported") is not True
    ):
        raise ValueError("memo hit requires the frozen supported execution audit")
    provenance = {
        "event": "memo_cache_hit",
        "entry_id": str(entry["id"]),
        "source_job_id": str(entry["source_job_id"]),
        "source_node_run_id": int(entry["source_node_run_id"]),
        "source_execution_generation": int(entry["source_execution_generation"]),
        "fingerprint_version": fingerprint.fingerprint_version,
        "fingerprint_hash": fingerprint.fingerprint_hash,
        "node_execution_started": False,
        "worker_claim_count": 0,
        "sandbox_start_count": 0,
        "business_external_http_count": 0,
    }
    snapshot[MEMO_AUDIT_KEY] = {**dict(audit), "reuse": provenance}
    return json.dumps(snapshot, sort_keys=True, default=str)


def node_memo_reuse_provenance(snapshot_json: str) -> Mapping[str, Any] | None:
    try:
        snapshot = json.loads(snapshot_json or "{}")
    except json.JSONDecodeError:
        return None
    audit = snapshot.get(MEMO_AUDIT_KEY) if isinstance(snapshot, dict) else None
    reuse = audit.get("reuse") if isinstance(audit, Mapping) else None
    if not isinstance(reuse, Mapping) or reuse.get("event") != "memo_cache_hit":
        return None
    return reuse
