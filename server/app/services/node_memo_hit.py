"""Exact active-entry lookup and fail-closed reusable-hit decisions.

State ownership follows docs/architecture/execution-generation.md §2.13: the
current source manifest is store-time evidence, while active entry+unreleased
refs are the reusable source authority and deletion roots. Only an empty active
set is a miss. Nonempty but incomplete, unreadable or unverifiable candidates
stay defer; only deterministic source 404/412 may try another entry. Unknown
S3/target failures stop immediately, and copied-but-unpublished objects never
become target authority.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from server.app.services.node_memo_copy import copy_memo_objects
from server.app.services.node_memo_fingerprint import NodeMemoFingerprint

logger = logging.getLogger(__name__)
_HASH = re.compile(r"[0-9a-f]{64}")
_VERSION = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class MemoHit:
    fingerprint: NodeMemoFingerprint
    entry: dict[str, Any]
    rows: tuple[dict[str, Any], ...]
    target_keys: tuple[str, ...]
    target_etags: tuple[str, ...]


@dataclass(frozen=True)
class MemoHitDecision:
    kind: str
    metadata: dict[str, Any]
    hit: MemoHit | None = None


def _valid_source_objects(
    entry: dict[str, Any],
    fingerprint: NodeMemoFingerprint,
    expected_outputs: tuple[str, ...],
) -> list[dict[str, Any]] | None:
    if (
        str(entry.get("workspace_id") or "") != fingerprint.workspace_id
        or str(entry.get("node_key") or "") != fingerprint.node_key
        or entry.get("fingerprint_version") != fingerprint.fingerprint_version
        or str(entry.get("fingerprint_hash") or "") != fingerprint.fingerprint_hash
        or str(entry.get("code_hash") or "") != fingerprint.code_hash
        or str(entry.get("input_hash") or "") != fingerprint.input_hash
        or str(entry.get("effective_config_hash") or "") != fingerprint.effective_config_hash
        or not str(entry.get("id") or "")
        or not str(entry.get("source_job_id") or "")
        or isinstance(entry.get("source_node_run_id"), bool)
        or not isinstance(entry.get("source_node_run_id"), int)
        or int(entry["source_node_run_id"]) < 1
        or isinstance(entry.get("source_execution_generation"), bool)
        or not isinstance(entry.get("source_execution_generation"), int)
        or int(entry["source_execution_generation"]) < 0
    ):
        return None
    objects = entry.get("objects")
    if not isinstance(objects, list) or len(objects) != len(expected_outputs):
        return None
    by_name: dict[str, dict[str, Any]] = {}
    prefix = f"jobs/{fingerprint.workspace_id}/{entry['source_job_id']}/.v/"
    for obj in objects:
        if not isinstance(obj, dict) or obj.get("released_at") is not None:
            return None
        name = obj.get("name")
        key = obj.get("storage_key")
        size = obj.get("size_bytes")
        content_hash = obj.get("content_hash")
        if (
            not isinstance(name, str)
            or name not in expected_outputs
            or name in by_name
            or not isinstance(key, str)
            or not key.startswith(prefix)
            or isinstance(size, bool)
            or not isinstance(size, int)
            or size < 0
            or not isinstance(content_hash, str)
            or _HASH.fullmatch(content_hash) is None
        ):
            return None
        version, separator, stored_name = key[len(prefix) :].partition("/")
        if (
            not separator
            or _VERSION.fullmatch(version) is None
            or stored_name not in {name, f"{name}.gz"}
        ):
            return None
        by_name[name] = obj
    if set(by_name) != set(expected_outputs):
        return None
    return [by_name[name] for name in expected_outputs]


def lookup_and_copy_node_memo(
    job_db: Any,
    object_store: Any,
    fingerprint: NodeMemoFingerprint,
    *,
    target_job_id: str,
    expected_outputs: tuple[str, ...],
) -> MemoHitDecision:
    """A proven empty set is a miss; every nonempty indeterminate result defers."""
    try:
        entries = job_db.list_node_memo_lookup_entries(
            fingerprint.workspace_id,
            fingerprint.node_key,
            fingerprint.fingerprint_version,
            fingerprint.fingerprint_hash,
        )
    except Exception:
        # #204 broad-except audit: the DB driver/pool surface is not a business
        # exception family. An unreadable candidate set is never a proven miss.
        logger.warning("node memo lookup unavailable", exc_info=True)
        return MemoHitDecision(
            "defer",
            fingerprint.event_metadata("memo_cache_defer", reason="lookup_unavailable"),
        )
    if not entries:
        return MemoHitDecision(
            "miss", fingerprint.event_metadata("memo_cache_miss", reason="no_active_entry")
        )

    storage = getattr(object_store, "storage", None)
    for entry in entries:
        objects = _valid_source_objects(entry, fingerprint, expected_outputs)
        if objects is None:
            logger.warning("node memo candidate has incomplete immutable authority")
            continue
        if storage is None:
            return MemoHitDecision(
                "defer",
                fingerprint.event_metadata("memo_cache_defer", reason="storage_unavailable"),
            )
        copied = copy_memo_objects(
            storage,
            workspace_id=fingerprint.workspace_id,
            target_job_id=target_job_id,
            node_key=fingerprint.node_key,
            objects=objects,
        )
        if not copied.ok:
            logger.warning("node memo candidate copy unavailable: %s", copied.failure)
            if copied.failure in {"source_missing", "source_precondition_failed"}:
                continue
            return MemoHitDecision(
                "defer",
                fingerprint.event_metadata(
                    "memo_cache_defer", reason="source_authority_unavailable"
                ),
            )
        hit = MemoHit(fingerprint, entry, copied.rows, copied.target_keys, copied.target_etags)
        metadata = {
            **fingerprint.event_metadata("memo_cache_hit"),
            "entry_id": str(entry["id"]),
            "source_job_id": str(entry["source_job_id"]),
            "source_node_run_id": int(entry["source_node_run_id"]),
            "source_execution_generation": int(entry["source_execution_generation"]),
            "target_job_id": target_job_id,
            "node_execution_started": False,
            "worker_claim_count": 0,
            "sandbox_start_count": 0,
            "business_external_http_count": 0,
            "cache_write_attempted": False,
        }
        return MemoHitDecision("hit", metadata, hit)
    return MemoHitDecision(
        "defer",
        fingerprint.event_metadata("memo_cache_defer", reason="source_authority_unavailable"),
    )
