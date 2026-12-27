"""Public, secret-safe node memo projections for job query responses."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from server.app.services.job_path_projection import resolve_record_paths
from server.app.services.node_memo_reuse import node_memo_reuse_provenance

_HASH = re.compile(r"[0-9a-f]{64}")
_EVENT_FIELDS = (
    "event",
    "reason",
    "execution_generation",
    "node_run_id",
    "fingerprint_version",
    "fingerprint_hash",
    "node_execution_started",
    "worker_claim_count",
    "sandbox_start_count",
    "business_external_http_count",
    "cache_write_attempted",
    "occurrence_count",
    "first_seen_at",
    "last_seen_at",
)


def memoized_code_declaration(node: Any) -> bool:
    return bool(
        node is not None
        and getattr(node, "memoize", False)
        and getattr(node, "node_type", "") == "code"
        and getattr(node, "shard", None) is None
        and getattr(node, "reduce", None) is None
        and not getattr(node, "material", False)
        and not getattr(node, "shared_resources", ())
        and getattr(node, "outputs", ())
    )


def public_memo_reuse(snapshot_json: Any) -> dict[str, Any] | None:
    provenance = node_memo_reuse_provenance(str(snapshot_json or ""))
    if provenance is None:
        return None
    entry_id = provenance.get("entry_id")
    source_job_id = provenance.get("source_job_id")
    fingerprint_hash = provenance.get("fingerprint_hash")
    integer_fields = (
        "source_node_run_id",
        "source_execution_generation",
        "fingerprint_version",
        "worker_claim_count",
        "sandbox_start_count",
        "business_external_http_count",
    )
    if (
        not isinstance(entry_id, str)
        or not entry_id
        or not isinstance(source_job_id, str)
        or not source_job_id
        or not isinstance(fingerprint_hash, str)
        or _HASH.fullmatch(fingerprint_hash) is None
        or any(
            isinstance(provenance.get(key), bool) or not isinstance(provenance.get(key), int)
            for key in integer_fields
        )
        or provenance["source_node_run_id"] < 1
        or provenance["source_execution_generation"] < 0
        or provenance["fingerprint_version"] < 1
        or provenance.get("node_execution_started") is not False
        or any(provenance[key] != 0 for key in integer_fields[3:])
    ):
        return None
    return {
        "entry_id": entry_id,
        "source_job_id": source_job_id,
        "source_node_run_id": provenance["source_node_run_id"],
        "source_execution_generation": provenance["source_execution_generation"],
        "fingerprint_version": provenance["fingerprint_version"],
        "fingerprint_hash": fingerprint_hash,
        "node_execution_started": False,
        "worker_claim_count": 0,
        "sandbox_start_count": 0,
        "business_external_http_count": 0,
    }


def public_memo_event(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {key: row.get(key) for key in _EVENT_FIELDS}


def with_public_memo_reuse(run: Mapping[str, Any]) -> dict[str, Any]:
    return {**run, "memo_reuse": public_memo_reuse(run.get("config_snapshot_json"))}


def project_node_runs(
    runs: list[dict[str, Any]], data_dir: Any, path_fields: set[str]
) -> list[dict[str, Any]]:
    return [
        with_public_memo_reuse(resolve_record_paths(run, data_dir, path_fields)) for run in runs
    ]


def project_job_node_summaries(summaries: list[dict[str, Any]], definition: Any) -> None:
    for summary in summaries:
        summary["memoize"] = memoized_code_declaration(
            definition.nodes.get(str(summary["node_key"]))
        )


def project_job_nodes(
    nodes: list[dict[str, Any]], definition: Any, event_rows: list[dict[str, Any]]
) -> None:
    events = {str(row["node_key"]): row for row in event_rows}
    for node in nodes:
        node_key = str(node["node_key"])
        node["memoize"] = memoized_code_declaration(definition.nodes.get(node_key))
        node["memo_event"] = public_memo_event(events.get(node_key))
