"""Execution-time audit and deterministic lookup decisions for node memoization.

Database access stays behind ``JobQueries``. This module never resolves a vault
reference or asks for ciphertext: its audit contains public config plus opaque
``secret_ref``/revision identities only. Finish consumes this frozen document;
it must not substitute the latest secret revision.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from server.app.jobs.queries.node_memo_execution import NodeMemoExecutionQueriesMixin
from server.app.services.connection_adapters import get_adapter
from server.app.services.node_memo_fingerprint import (
    MEMO_AUDIT_KEY,
    MEMO_AUDIT_VERSION,
    NodeMemoFingerprint,
    canonical_json,
    stage_local_input_refs,
)
from server.app.services.runtime_reserved_config import TIMEOUT_KEY
from server.app.services.workflow_revision_format import definition_from_job_snapshot

logger = logging.getLogger(__name__)


class MemoConfigError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _properties(schema: Mapping[str, Any]) -> Mapping[str, Any]:
    properties = schema.get("properties")
    return properties if isinstance(properties, Mapping) else {}


def _is_secret(prop: Any) -> bool:
    return isinstance(prop, Mapping) and bool(prop.get("secret") or prop.get("secret_ref"))


def _secret_names(schema: Mapping[str, Any], config: Mapping[str, Any]) -> list[str]:
    properties = _properties(schema)
    names: set[str] = set()
    for key, value in config.items():
        if key == TIMEOUT_KEY or not _is_secret(properties.get(key)):
            continue
        if isinstance(value, Mapping) and set(value) == {"secret_ref"}:
            names.add(str(value["secret_ref"]))
    return sorted(names)


def _connection_key(schema: Mapping[str, Any], config: Mapping[str, Any]) -> str:
    key = str(config.get("connection") or "").strip()
    if not key and config.get("token"):
        return ""
    if key:
        return key
    prop = _properties(schema).get("connection")
    return str(prop.get("default") or "").strip() if isinstance(prop, Mapping) else ""


def _revision(revisions: Mapping[str, Any], name: str) -> str:
    raw = revisions.get(name)
    if raw is None:
        raise MemoConfigError("secret_revision_missing")
    try:
        return str(UUID(str(raw)))
    except (ValueError, AttributeError) as exc:
        raise MemoConfigError("secret_revision_invalid") from exc


def _connection_document(identity: Mapping[str, Any], key: str) -> dict[str, Any]:
    row = identity.get("connection")
    if not isinstance(row, Mapping):
        raise MemoConfigError("connection_identity_missing")
    try:
        stored = json.loads(str(row.get("config_json") or "{}"))
    except json.JSONDecodeError as exc:
        raise MemoConfigError("connection_config_invalid") from exc
    if not isinstance(stored, dict):
        raise MemoConfigError("connection_config_invalid")
    connection_type = str(row.get("type") or "")
    try:
        secret_keys = frozenset(get_adapter(connection_type).secret_keys)
    except Exception as exc:
        # #204 broad-except audit: adapter discovery is platform plugin code;
        # any failure means the public/secret split cannot be proven, so only
        # memoization is disabled. The exception never enters the audit.
        raise MemoConfigError("connection_adapter_unavailable") from exc
    revisions = identity.get("instance_revisions") or {}
    public: dict[str, Any] = {}
    for field, value in stored.items():
        if field not in secret_keys:
            if isinstance(value, Mapping) and "secret_ref" in value:
                raise MemoConfigError("connection_config_invalid")
            public[field] = value
            continue
        if not isinstance(value, Mapping) or set(value) != {"secret_ref"}:
            raise MemoConfigError("connection_secret_plaintext")
        name = str(value["secret_ref"])
        public[field] = {
            "secret_ref": name,
            "revision": _revision(revisions, name),
        }
    return {
        "key": key,
        "type": connection_type,
        "enabled": bool(row.get("enabled")),
        "config": public,
    }


def build_effective_config_document(
    schema: Mapping[str, Any],
    config: Mapping[str, Any],
    identity: Mapping[str, Any],
) -> dict[str, Any]:
    """Project the pre-vault effective config into a secret-safe exact identity."""
    properties = _properties(schema)
    revisions = identity.get("workspace_revisions") or {}
    document: dict[str, Any] = {}
    for key in sorted(config):
        if key == TIMEOUT_KEY or key == "connection_config" or key not in properties:
            continue
        value = config[key]
        if not _is_secret(properties.get(key)):
            document[key] = value
            continue
        if value is None or value == "":
            document[key] = {"empty": True}
            continue
        if not isinstance(value, Mapping) or set(value) != {"secret_ref"}:
            raise MemoConfigError("secret_plaintext")
        name = str(value["secret_ref"])
        document[key] = {
            "secret_ref": name,
            "revision": _revision(revisions, name),
        }
    connection_key = _connection_key(schema, config)
    connection = _connection_document(identity, connection_key) if connection_key else None
    # Validate the complete document before it reaches the persisted audit.
    canonical_json(document)
    canonical_json(connection)
    return {"config": document, "connection": connection}


def _freeze_node_memo_audit(
    *,
    node: Any,
    config_schema: Mapping[str, Any],
    effective_config: Mapping[str, Any],
    workspace_id: str,
    read_identity: Callable[[], Mapping[str, Any]],
) -> dict[str, Any]:
    if not getattr(node, "memoize", False):
        return {}
    try:
        document = build_effective_config_document(config_schema, effective_config, read_identity())
        return {
            "version": MEMO_AUDIT_VERSION,
            "supported": True,
            "reason": "",
            "effective_config": document,
        }
    except MemoConfigError as exc:
        return {"version": MEMO_AUDIT_VERSION, "supported": False, "reason": exc.reason}
    except Exception:
        # #204 broad-except audit: this optional audit performs DB and adapter
        # reads before execution. Any failure means execution identity cannot
        # be proven, so the node continues with memo store disabled. The full
        # traceback is logged; no config or secret value enters the audit.
        logger.warning(
            "node memo identity audit unavailable for workspace %s node %s",
            workspace_id,
            getattr(node, "key", ""),
            exc_info=True,
        )
        return {
            "version": MEMO_AUDIT_VERSION,
            "supported": False,
            "reason": "identity_unavailable",
        }


def freeze_node_memo_audit(
    job_db: Any,
    *,
    node: Any,
    config_schema: Mapping[str, Any],
    effective_config: Mapping[str, Any],
    workspace_id: str,
) -> dict[str, Any]:
    """Freeze the local pre-vault dispatch identity without a nested checkout."""
    return _freeze_node_memo_audit(
        node=node,
        config_schema=config_schema,
        effective_config=effective_config,
        workspace_id=workspace_id,
        read_identity=lambda: job_db.read_node_memo_identity(
            workspace_id,
            _secret_names(config_schema, effective_config),
            _connection_key(config_schema, effective_config),
        ),
    )


def freeze_node_memo_audit_tx(
    conn: Any,
    *,
    node: Any,
    config_schema: Mapping[str, Any],
    effective_config: Mapping[str, Any],
    workspace_id: str,
) -> dict[str, Any]:
    """Ride the remote claim transaction for the same execution-time identity."""
    return _freeze_node_memo_audit(
        node=node,
        config_schema=config_schema,
        effective_config=effective_config,
        workspace_id=workspace_id,
        read_identity=lambda: NodeMemoExecutionQueriesMixin.read_node_memo_identity_tx(
            conn,
            workspace_id,
            _secret_names(config_schema, effective_config),
            _connection_key(config_schema, effective_config),
        ),
    )


def attach_node_memo_audit(snapshot_json: str, audit: Mapping[str, Any]) -> str:
    if not audit:
        return snapshot_json
    snapshot = json.loads(snapshot_json or "{}")
    if not isinstance(snapshot, dict):
        raise ValueError("node run config audit must be a JSON object")
    snapshot[MEMO_AUDIT_KEY] = dict(audit)
    return json.dumps(snapshot, sort_keys=True, default=str)


def attach_remote_node_memo_audit(
    conn: Any,
    selected: Mapping[str, Any],
    manifest: Mapping[str, Any],
    kind: str,
    snapshot_json: str,
) -> str:
    """Project a remote code claim through the shared execution-audit builder."""
    if kind != "code":
        return snapshot_json
    memo_node = memo_node_from_job(
        {"workflow_definition_snapshot_json": selected.get("job_definition_snapshot_json")},
        str(selected["node_key"]),
    )
    if memo_node is None:
        return snapshot_json
    if quality_replay_pins(
        NodeMemoExecutionQueriesMixin.read_node_memo_run_pins_tx(conn, str(selected["job_id"]))
    ):
        return snapshot_json
    audit = freeze_node_memo_audit_tx(
        conn,
        node=memo_node,
        config_schema=manifest.get("config_schema") or {},
        effective_config={
            **(manifest.get("config") or {}),
            **(manifest.get("secret_config") or {}),
        },
        workspace_id=str(selected["workspace_id"]),
    )
    return attach_node_memo_audit(snapshot_json, audit)


def frozen_node_memo_config(snapshot_json: str) -> tuple[bool, str, Mapping[str, Any]]:
    """Read only the execution-frozen audit consumed by finish."""
    try:
        snapshot = json.loads(snapshot_json or "{}")
    except json.JSONDecodeError:
        return False, "audit_invalid", {}
    audit = snapshot.get(MEMO_AUDIT_KEY) if isinstance(snapshot, dict) else None
    if not isinstance(audit, Mapping) or audit.get("version") != MEMO_AUDIT_VERSION:
        return False, "audit_missing", {}
    if audit.get("supported") is not True:
        return False, str(audit.get("reason") or "audit_unsupported"), {}
    document = audit.get("effective_config")
    if not isinstance(document, Mapping):
        return False, "audit_invalid", {}
    return True, "", document


def memo_node_from_job(job: Mapping[str, Any], node_key: str) -> Any | None:
    definition = definition_from_job_snapshot(dict(job))
    node = definition.nodes.get(node_key) if definition is not None else None
    return node if node is not None and getattr(node, "memoize", False) else None


def quality_replay_pins(frozen_pins_json: Any) -> bool:
    if not frozen_pins_json:
        return False
    try:
        pins = json.loads(str(frozen_pins_json))
    except json.JSONDecodeError:
        return True
    return not isinstance(pins, dict) or "quality_replay" in pins


def local_execution_input_refs(context: Any, job_db: Any) -> tuple[tuple[str, str], ...]:
    """Freeze local inputs only for an eligible, non-replay execution attempt."""
    if job_db is None or memo_node_from_job(context.job, str(context.node_key)) is None:
        return ()
    try:
        run_id = str(context.job.get("run_id") or "")
        if run_id:
            run = job_db.get_run(run_id)
            if run is None or quality_replay_pins(run.get("frozen_pins_json")):
                return ()
        return stage_local_input_refs(context.job_dir, context.inputs)
    except Exception:
        # #204 broad-except audit: optional pre-execution metadata reads cover
        # DB and filesystem failures. The real executor remains authoritative
        # for missing inputs; an unproven memo identity simply disables store.
        logger.warning("local node memo input freeze unavailable", exc_info=True)
        return ()


@dataclass(frozen=True)
class MemoLookupDecision:
    kind: str
    metadata: Mapping[str, Any]


def definite_miss_or_defer(job_db: Any, fingerprint: NodeMemoFingerprint) -> MemoLookupDecision:
    """A reusable lookup verdict; no artifact restore or execution skipping.

    An empty active-entry set is a definite miss. A nonempty set is only
    ``not_miss`` (P1a deliberately has no hit verdict). Read failures are defer,
    never a miss and never a reason to invalidate an entry.
    """
    try:
        entries = job_db.list_active_node_memo_entries(
            fingerprint.workspace_id,
            fingerprint.node_key,
            fingerprint.fingerprint_version,
            fingerprint.fingerprint_hash,
            limit=1,
        )
    except Exception:
        # #204 broad-except audit: lookup availability is a DB surface, not a
        # business exception family. Unknown outcomes stay distinguishable
        # from a proven empty set and never cause cache mutation.
        logger.warning("node memo lookup unavailable", exc_info=True)
        return MemoLookupDecision(
            "defer", fingerprint.event_metadata("memo_cache_defer", reason="lookup_unavailable")
        )
    if entries:
        return MemoLookupDecision("not_miss", {})
    return MemoLookupDecision(
        "miss", fingerprint.event_metadata("memo_cache_miss", reason="no_active_entry")
    )
