"""Instance-scope secret vault (instance_secrets table).

Same Fernet semantics as the per-workspace vault (see
:mod:`server.app.services.vault`) but not bound to any workspace: external
connection credentials shared across workspaces live here
(VAULT-SECRET-001). Plaintext never crosses this module's boundary — getters
return it only to in-memory consumers, and API responses carry ref markers.
"""

from __future__ import annotations

from typing import Any

from server.app.db.dialect import ConnectSource
from server.app.db.transaction import read_connection, write_transaction
from server.app.services.node_memo_vault import (
    VersionedSecrets,
    resolve_versioned_config,
    resolve_versioned_secrets,
    versioned_secret_names,
)
from server.app.services.vault import _MAX_NAME_LENGTH, VaultError, _fernet


class InstanceVaultService:
    """Fernet encryption plus instance_secrets persistence in one boundary.

    ``database_dsn`` accepts the JobQueries facade or a bare DSN string
    (BOUNDARY-DATA-001, #187); production wiring passes the facade.
    """

    def __init__(
        self, database_dsn: ConnectSource, settings_config: dict[str, Any] | None = None
    ) -> None:
        self._dsn = database_dsn
        self._settings_config = settings_config

    def set(self, name: str, plaintext: str) -> str:
        ciphertext = self.encrypt(name, plaintext)
        with write_transaction(self._dsn) as conn:
            return self.set_in(conn, name, ciphertext)

    def encrypt(self, name: str, plaintext: str) -> str:
        """Validate and encrypt without persisting."""
        # Transactional callers (e.g. ConnectionService) combine this with
        # set_in / delete_in to commit vault changes in the same transaction
        # as the rows referencing them.
        if not name or len(name) > _MAX_NAME_LENGTH:
            raise VaultError(f"invalid instance secret name {name!r}")
        if not plaintext:
            raise VaultError("instance secret value must be a non-empty string")
        return _fernet(self._settings_config).encrypt(plaintext.encode("utf-8")).decode("utf-8")

    @staticmethod
    def set_in(conn: Any, name: str, ciphertext: str) -> str:
        # Upsert an already-encrypted entry inside the caller's transaction.
        row = conn.execute(
            """
            insert into instance_secrets(name, ciphertext)
            values (%s, %s)
            on conflict(name)
            do update set ciphertext=excluded.ciphertext, revision=excluded.revision,
              updated_at=current_timestamp
            returning revision
            """,
            (name, ciphertext),
        ).fetchone()
        return str(row["revision"])

    def get_versioned(self, name: str) -> VersionedSecrets:
        """Return one instance secret's plaintext and revision from the same row."""
        row = self._read_row(name)
        if row is None:
            return VersionedSecrets({name: None}, {})
        return resolve_versioned_secrets({name: {"secret_ref": name}}, [row], self._settings_config)

    def get(self, name: str) -> str | None:
        """Return the decrypted plaintext, or None when the entry is missing.

        Callers must keep the plaintext in memory only: never persist it and
        never include it in an API response.
        """
        value = self.get_versioned(name).values[name]
        return str(value) if value is not None else None

    def _read_row(self, name: str) -> Any:
        with read_connection(self._dsn) as conn:
            return conn.execute(
                "select name, ciphertext, revision from instance_secrets where name=%s", (name,)
            ).fetchone()

    def get_revision(self, name: str) -> str | None:
        """Return only the opaque ABA-resistant identity for fingerprinting."""
        row = self._read_row(name)
        return None if row is None else str(row["revision"])

    def delete(self, name: str) -> None:
        with write_transaction(self._dsn) as conn:
            self.delete_in(conn, name)

    @staticmethod
    def delete_in(conn: Any, name: str) -> None:
        # Delete an entry inside the caller's transaction.
        conn.execute("delete from instance_secrets where name=%s", (name,))

    def resolve_secret_refs_versioned(self, config: dict[str, Any]) -> VersionedSecrets:
        secrets: dict[str, VersionedSecrets] = {}

        def get_once(name: str) -> VersionedSecrets:
            if name not in secrets:
                secrets[name] = self.get_versioned(name)
            return secrets[name]

        return resolve_versioned_config(config, get_once)

    @staticmethod
    def resolve_secret_refs_versioned_tx(
        conn: Any, config: dict[str, Any], settings_config: dict[str, Any] | None
    ) -> VersionedSecrets:
        from server.app.jobs.queries.node_memo_execution import NodeMemoExecutionQueriesMixin

        names = versioned_secret_names(config)
        if not names:
            return VersionedSecrets(dict(config), {})
        rows = NodeMemoExecutionQueriesMixin.read_instance_secret_versions_tx(conn, names)
        return resolve_versioned_secrets(config, rows, settings_config)

    def resolve_secret_refs(self, config: dict[str, Any]) -> dict[str, Any]:
        """Return a copy with ``{"secret_ref": name}`` values replaced by plaintext."""
        resolved = dict(config)
        for key, value in config.items():
            if not (isinstance(value, dict) and "secret_ref" in value):
                continue
            name = str(value["secret_ref"])
            plaintext = self.get(name)
            if plaintext is None:
                raise VaultError(f"instance secret {name!r} not found")
            resolved[key] = plaintext
        return resolved
