"""Single versioned execution-config resolution for local and remote code nodes.

Configuration-channel matrix (execution value / public identity / trust / memo):
- declared public: canonical value / same value / frozen schema + config / supported.
- declared secret: resolved plaintext or legacy plaintext / empty or ref+canonical
  UUID / one versioned vault pair / plaintext is unsupported but still executes.
- unknown: unchanged or Vault-resolved value / none / no schema declaration /
  unscoped_config; execution continues.
- versioned connection: public values + secrets + token, injected after the builder /
  versioned document / DB row + adapter + versioned vault / invalid fields unsupported.
- caller legacy connection_config: retained only without a versioned connection /
  none / no trusted projection / unscoped_config. A versioned connection overwrites
  it, so only then is the caller block excluded from identity.
- internal connection_config injection: post-builder execution only / never public
  config / prepared connection / direct fingerprints reject it in the config channel.
- old frozen audit: execution already happened / no new identity / no fixed-resolver
  provenance / audit_unsupported_version. Audit and fingerprint v2 carry explicit
  versioned_resolver_v2 provenance; v1 never stores another entry.

Per-pass caches bind the complete revision-frozen node, canonical schema and
effective config through a memory-only digest. Adapters and acquired tokens use
isolated deep copies and channels. Direct/batch/pending-spool/validator paths
share the same store gate; external compute requires endpoint/payload/effect proof.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from typing import Any, cast

from server.app.jobs.queries.node_memo_execution import NodeMemoExecutionQueriesMixin
from server.app.services.connection_tokens import ConnectionTokenService
from server.app.services.instance_vault import InstanceVaultService
from server.app.services.job_errors import InvalidOperationError, NotFoundError
from server.app.services.node_memo import (
    MEMO_AUDIT_VERSION,
    MemoConfigError,
    _connection_key,
    attach_node_memo_audit,
    build_effective_config_document,
)
from server.app.services.node_memo_fingerprint import canonical_json
from server.app.services.node_memo_public_identity import canonical_public_value
from server.app.services.node_memo_support_connection import invalid_public_connection_fields
from server.app.services.vault import VaultService


@dataclass(frozen=True)
class VersionedConnection:
    key: str
    adapter: Any
    public_config: dict[str, Any]
    secrets: dict[str, str]
    document: dict[str, Any]
    invalid_public_fields: frozenset[str]


@dataclass(frozen=True)
class VersionedNodeConfig:
    config: dict[str, Any]
    audit: dict[str, Any]
    connection: VersionedConnection | None


def _versioned_connection(
    identity: dict[str, Any],
    job_db: Any,
    tokens: ConnectionTokenService,
    key: str,
    conn: Any | None,
) -> VersionedConnection:
    row = identity["connection"]
    if row is None:
        raise NotFoundError(f"connection {key!r} 不存在")
    if not row["enabled"]:
        raise InvalidOperationError(f"connection {key!r} 已停用")
    adapter = tokens._connections._adapter(str(row["type"]))
    stored = tokens._connections._decode_config(row)
    if conn is None:
        secret_resolution = InstanceVaultService(
            job_db, tokens._settings_config
        ).resolve_secret_refs_versioned(stored)
    else:
        secret_resolution = InstanceVaultService.resolve_secret_refs_versioned_tx(
            conn, stored, tokens._settings_config
        )
    public_config = canonical_public_value(
        {
            field: value
            for field, value in secret_resolution.values.items()
            if field not in adapter.secret_keys
        }
    )
    secrets = {
        field: str(secret_resolution.values[field])
        for field in adapter.secret_keys
        if field in secret_resolution.values
    }
    safe_config: dict[str, Any] = {}
    for field, value in stored.items():
        if field not in adapter.secret_keys and not (
            isinstance(value, dict) and "secret_ref" in value
        ):
            safe_config[field] = value
            continue
        name = str(value["secret_ref"])
        safe_config[field] = {
            "secret_ref": name,
            "revision": secret_resolution.revisions[name],
        }
    return VersionedConnection(
        key=key,
        adapter=adapter,
        public_config=public_config,
        secrets=secrets,
        document=canonical_public_value(
            {
                "key": key,
                "type": str(row["type"]),
                "enabled": bool(row["enabled"]),
                "config": safe_config,
            }
        ),
        invalid_public_fields=invalid_public_connection_fields(stored),
    )


def resolve_versioned_connection(
    job_db: Any, tokens: ConnectionTokenService, key: str, workspace_id: str
) -> VersionedConnection:
    identity = job_db.read_node_memo_identity(workspace_id, [], key)
    return _versioned_connection(identity, job_db, tokens, key, None)


def resolve_versioned_connection_tx(
    conn: Any, job_db: Any, tokens: ConnectionTokenService, key: str, workspace_id: str
) -> VersionedConnection:
    identity = NodeMemoExecutionQueriesMixin.read_node_memo_identity_tx(conn, workspace_id, [], key)
    return _versioned_connection(identity, job_db, tokens, key, conn)


def resolve_versioned_node_config(
    job_db: Any,
    settings_config: dict[str, Any] | None,
    *,
    node: Any,
    config_schema: dict[str, Any],
    effective_config: dict[str, Any],
    workspace_id: str,
    conn: Any | None = None,
) -> VersionedNodeConfig:
    """Resolve execution plaintext and memo identity as one inseparable result."""
    if conn is None:
        secrets = VaultService(job_db, settings_config).resolve_secret_refs_versioned(
            effective_config, workspace_id
        )
    else:
        secrets = VaultService.resolve_secret_refs_versioned_tx(
            conn, effective_config, workspace_id, settings_config
        )
    connection_key = _connection_key(config_schema, effective_config)
    tokens = ConnectionTokenService(job_db, settings_config)
    if not connection_key:
        connection = None
    elif conn is None:
        connection = resolve_versioned_connection(job_db, tokens, connection_key, workspace_id)
    else:
        connection = resolve_versioned_connection_tx(
            conn, job_db, tokens, connection_key, workspace_id
        )
    identity = {
        "workspace_revisions": secrets.revisions,
        "versioned_connection": connection.document if connection is not None else None,
    }
    try:
        document = build_effective_config_document(config_schema, effective_config, identity)
        if connection is not None and connection.invalid_public_fields:
            audit = {
                "version": MEMO_AUDIT_VERSION,
                "supported": False,
                "reason": "non_scalar_public_config",
                "effective_config": document,
            }
        else:
            audit = {
                "version": MEMO_AUDIT_VERSION,
                "supported": True,
                "reason": "",
                "effective_config": document,
            }
    except MemoConfigError as exc:
        audit = {"version": MEMO_AUDIT_VERSION, "supported": False, "reason": exc.reason}
    return VersionedNodeConfig(secrets.values, audit, connection)


def materialize_versioned_node_config(
    prepared: VersionedNodeConfig, database_dsn: Any, settings_config: dict[str, Any] | None
) -> dict[str, Any]:
    """Attach only a short-lived token to the already prepared execution values."""
    config = cast("dict[str, Any]", canonical_public_value(prepared.config))
    if prepared.connection is not None:
        config["connection_config"] = ConnectionTokenService(
            database_dsn, settings_config
        ).runtime_config_resolved(prepared.connection)
    return config


def resolve_memo_dispatch_config(
    worker: Any,
    *,
    node: Any,
    config_schema: dict[str, Any],
    effective_config: dict[str, Any],
    snapshot_json: str,
    workspace_id: str,
) -> tuple[dict[str, Any], str]:
    """Cache execution values and memo audit, attaching each run's own snapshot."""
    try:
        cache_key = hashlib.sha256(
            canonical_json((asdict(node), config_schema, effective_config)).encode("utf-8")
        ).hexdigest()
    except (TypeError, ValueError):
        cache_key = ""
    cache = worker.state.secret_memo
    key = (workspace_id, node.key, "versioned_dispatch", cache_key)
    cached = cache.get(key) if cache_key else None
    if cached is None:
        prepared = resolve_versioned_node_config(
            worker.job_db,
            worker.settings.config,
            node=node,
            config_schema=config_schema,
            effective_config=effective_config,
            workspace_id=workspace_id,
        )
        config = materialize_versioned_node_config(prepared, worker.job_db, worker.settings.config)
        audit = prepared.audit
        if cache_key:
            cache[key] = (config, audit)
    else:
        config, audit = cast("tuple[dict[str, Any], dict[str, Any]]", cached)
    return config, attach_node_memo_audit(snapshot_json, audit)
