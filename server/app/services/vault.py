"""Encrypted per-workspace secret vault (spec D12–D14, VAULT-SECRET-001).

Secrets are stored Fernet-encrypted in the ``workspace_secrets`` table. The
master key comes from ``AGENT_LEGION_VAULT_MASTER_KEY`` /
``AGENT_LEGION_VAULT_MASTER_KEY_FILE`` (mapped onto ``vault.master_key`` /
``vault.master_key_file`` in the application config). The server starts
without a key, but vault writes and ``secret_ref`` resolution raise
``VaultMasterKeyMissingError`` until one is configured.

Plaintext never crosses this module's boundary: ``VaultService.get`` returns
it only to in-memory consumers (CMS token resolution, log redaction), and API
responses carry names and metadata exclusively.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, cast

from cryptography.fernet import Fernet

from server.app.db.dialect import ConnectSource
from server.app.db.rowmap import iso_optional
from server.app.db.transaction import read_connection, write_transaction
from server.app.services.node_memo_vault import (
    VersionedSecrets,
    resolve_versioned_secrets,
    versioned_secret_names,
)
from server.app.services.node_memo_vault import (
    collect_vault_plaintexts as collect_vault_plaintexts,
)

_MAX_NAME_LENGTH = 128


class VaultError(RuntimeError):
    """Base error for vault operations."""


class VaultMasterKeyMissingError(VaultError):
    """Raised when a vault operation needs a master key that is not configured."""


def _read_key_file(path: str) -> str:
    return Path(path).read_text(encoding="utf-8").strip()


def resolve_master_key(settings_config: dict[str, Any] | None = None) -> str | None:
    """Resolve the Fernet master key: env, env file, then mapped config."""
    key = os.environ.get("AGENT_LEGION_VAULT_MASTER_KEY", "").strip()
    if key:
        return key
    key_file = os.environ.get("AGENT_LEGION_VAULT_MASTER_KEY_FILE", "").strip()
    if key_file:
        return _read_key_file(key_file)
    if isinstance(settings_config, dict):
        vault = settings_config.get("vault")
        if isinstance(vault, dict):
            configured = str(vault.get("master_key") or "").strip()
            if configured:
                return configured
            configured_file = str(vault.get("master_key_file") or "").strip()
            if configured_file:
                return _read_key_file(configured_file)
    return None


def _fernet(settings_config: dict[str, Any] | None) -> Fernet:
    key = resolve_master_key(settings_config)
    if key is None:
        raise VaultMasterKeyMissingError(
            "Vault master key is not configured; set AGENT_LEGION_VAULT_MASTER_KEY "
            "or AGENT_LEGION_VAULT_MASTER_KEY_FILE"
        )
    try:
        return Fernet(key.encode("utf-8"))
    except ValueError as exc:
        raise VaultError("Vault master key is not a valid Fernet key") from exc


def _timestamp(value: Any) -> str:
    # #278: vault's serialization deliberately diverged from the shared
    # ``iso_optional`` (None → None) — these columns are ``not null`` in the
    # schema, so a None here means a legacy/degenerate row and the API shape
    # stays ``str``; the fallback renders it as "None" exactly like the old
    # private helper did instead of leaking null into a str-typed field.
    rendered = iso_optional(value)
    return rendered if rendered is not None else str(value)


def _metadata(row: Any) -> dict[str, Any]:
    return {
        "name": str(row["name"]),
        "created_at": _timestamp(row["created_at"]),
        "updated_at": _timestamp(row["updated_at"]),
        "revision": str(row["revision"]),
    }


class VaultService:
    """Fernet encryption plus workspace_secrets persistence in one boundary.

    ``database_dsn`` accepts the JobQueries facade or a bare DSN string
    (BOUNDARY-DATA-001, #187): production wiring passes the facade; tests
    and CLI entry points keep the DSN form. The value only feeds the
    read/write connection helpers below.
    """

    def __init__(
        self,
        database_dsn: ConnectSource,
        settings_config: dict[str, Any] | None = None,
        memo: dict[Any, Any] | None = None,
    ) -> None:
        self._dsn = database_dsn
        self._settings_config = settings_config
        # Optional caller-owned memo keyed (workspace_id, name): the workflow
        # worker passes a per-pass dict so one scheduling pass re-reads a
        # secret_ref only once no matter how many nodes claim it (issue #124).
        # Values stay memory-only, same as any resolved plaintext
        # (VAULT-SECRET-001); the memo's lifetime bounds staleness, and
        # set/delete through this instance drop the entry immediately.
        self._memo = memo

    def set(self, workspace_id: str, name: str, plaintext: str) -> dict[str, Any]:
        if not name or len(name) > _MAX_NAME_LENGTH:
            raise VaultError(f"invalid vault secret name {name!r}")
        if not plaintext:
            raise VaultError("vault secret value must be a non-empty string")
        ciphertext = (
            _fernet(self._settings_config).encrypt(plaintext.encode("utf-8")).decode("utf-8")
        )
        with write_transaction(self._dsn) as conn:
            row = conn.execute(
                """
                insert into workspace_secrets(workspace_id, name, ciphertext)
                values (%s, %s, %s)
                on conflict(workspace_id, name)
                do update set ciphertext=excluded.ciphertext, revision=excluded.revision,
                  updated_at=current_timestamp
                returning name, created_at, updated_at, revision
                """,
                (workspace_id, name, ciphertext),
            ).fetchone()
        if self._memo is not None:
            self._memo.pop((workspace_id, name), None)
        return _metadata(row)

    def get_versioned(self, workspace_id: str, name: str) -> VersionedSecrets:
        """Return one secret's plaintext and revision from the same row."""
        key = (workspace_id, name)
        if self._memo is not None and key in self._memo:
            return cast("VersionedSecrets", self._memo[key])
        with read_connection(self._dsn) as conn:
            row = conn.execute(
                "select name, ciphertext, revision from workspace_secrets where workspace_id=%s and name=%s",
                (workspace_id, name),
            ).fetchone()
        if row is None:
            resolved = VersionedSecrets({name: None}, {})
        else:
            resolved = resolve_versioned_secrets(
                {name: {"secret_ref": name}}, [row], self._settings_config
            )
        if self._memo is not None:
            self._memo[key] = resolved
        return resolved

    def get(self, workspace_id: str, name: str) -> str | None:
        """Return the decrypted plaintext, or None when the entry is missing.

        Callers must keep the plaintext in memory only: never persist it and
        never include it in an API response.
        """
        value = self.get_versioned(workspace_id, name).values[name]
        return str(value) if value is not None else None

    def delete(self, workspace_id: str, name: str) -> None:
        with write_transaction(self._dsn) as conn:
            conn.execute(
                "delete from workspace_secrets where workspace_id=%s and name=%s",
                (workspace_id, name),
            )
        if self._memo is not None:
            self._memo.pop((workspace_id, name), None)

    def get_revision(self, workspace_id: str, name: str) -> str | None:
        """Return only the opaque ABA-resistant identity for fingerprinting."""
        with read_connection(self._dsn) as conn:
            row = conn.execute(
                "select revision from workspace_secrets where workspace_id=%s and name=%s",
                (workspace_id, name),
            ).fetchone()
        return None if row is None else str(row["revision"])

    def list(self, workspace_id: str) -> list[dict[str, Any]]:
        """Names and metadata only — never ciphertext or plaintext."""
        with read_connection(self._dsn) as conn:
            rows = conn.execute(
                "select name, created_at, updated_at, revision from workspace_secrets"
                " where workspace_id=%s order by name",
                (workspace_id,),
            ).fetchall()
        return [_metadata(row) for row in rows]

    def resolve_secret_refs_versioned(
        self, config: dict[str, Any], workspace_id: str
    ) -> VersionedSecrets:
        """Resolve plaintext and revisions from one database row snapshot."""
        resolved = dict(config)
        revisions: dict[str, str] = {}
        for key, value in config.items():
            if not isinstance(value, dict) or "secret_ref" not in value:
                continue
            name = str(value["secret_ref"])
            secret = self.get_versioned(workspace_id, name)
            if secret.values[name] is None:
                raise VaultError(f"vault secret {name!r} not found for workspace {workspace_id!r}")
            resolved[key] = secret.values[name]
            revisions[name] = secret.revisions[name]
        return VersionedSecrets(resolved, revisions)

    @staticmethod
    def resolve_secret_refs_versioned_tx(
        conn: Any, config: dict[str, Any], workspace_id: str, settings_config: dict[str, Any] | None
    ) -> VersionedSecrets:
        from server.app.jobs.queries.node_memo_execution import NodeMemoExecutionQueriesMixin

        names = versioned_secret_names(config)
        if not names:
            return VersionedSecrets(dict(config), {})
        rows = NodeMemoExecutionQueriesMixin.read_workspace_secret_versions_tx(
            conn, workspace_id, names
        )
        return resolve_versioned_secrets(config, rows, settings_config)

    def resolve_secret_refs(self, config: dict[str, Any], workspace_id: str) -> dict[str, Any]:
        """Return a copy with ``{"secret_ref": name}`` values replaced by plaintext.

        Plain string values pass through unchanged (spec D14 compatibility
        window: legacy bindings and batch payloads still carry plaintext
        tokens). Resolution is in-memory only.
        """
        resolved = dict(config)
        for key, value in config.items():
            if not (isinstance(value, dict) and "secret_ref" in value):
                continue
            name = str(value["secret_ref"])
            plaintext = self.get(workspace_id, name)
            if plaintext is None:
                raise VaultError(f"vault secret {name!r} not found for workspace {workspace_id!r}")
            resolved[key] = plaintext
        return resolved
