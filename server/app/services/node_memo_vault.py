"""Pure secret-ref projection shared by workspace and instance vaults."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from cryptography.fernet import InvalidToken


@dataclass(frozen=True)
class VersionedSecrets:
    values: dict[str, Any]
    revisions: dict[str, str]


def versioned_secret_names(config: dict[str, Any]) -> list[str]:
    return sorted(
        {
            str(value["secret_ref"])
            for value in config.values()
            if isinstance(value, dict) and "secret_ref" in value
        }
    )


def resolve_versioned_secrets(
    config: dict[str, Any], rows: list[Any], settings_config: dict[str, Any] | None
) -> VersionedSecrets:
    """Resolve refs from one row snapshot, returning plaintext and its revisions."""
    from server.app.services.vault import VaultError, _fernet

    by_name = {str(row["name"]): row for row in rows}
    resolved = dict(config)
    revisions: dict[str, str] = {}
    for key, value in config.items():
        if not isinstance(value, dict) or "secret_ref" not in value:
            continue
        name = str(value["secret_ref"])
        row = by_name.get(name)
        if row is None:
            raise VaultError(f"vault secret {name!r} not found")
        try:
            resolved[key] = (
                _fernet(settings_config)
                .decrypt(str(row["ciphertext"]).encode("utf-8"))
                .decode("utf-8")
            )
        except InvalidToken as exc:
            raise VaultError(
                f"vault secret {name!r} cannot be decrypted with the configured master key"
            ) from exc
        revisions[name] = str(row["revision"])
    return VersionedSecrets(resolved, revisions)


def resolve_versioned_config(config: dict[str, Any], get_secret: Any) -> VersionedSecrets:
    from server.app.services.vault import VaultError

    resolved = dict(config)
    revisions: dict[str, str] = {}
    for key, value in config.items():
        if not isinstance(value, dict) or "secret_ref" not in value:
            continue
        name = str(value["secret_ref"])
        secret = get_secret(name)
        if secret.values[name] is None:
            raise VaultError(f"vault secret {name!r} not found")
        resolved[key] = secret.values[name]
        revisions[name] = secret.revisions[name]
    return VersionedSecrets(resolved, revisions)


def collect_vault_plaintexts(vault: Any, workspace_id: str) -> list[str]:
    from server.app.services.vault import VaultError

    try:
        values = []
        for entry in vault.list(workspace_id):
            plaintext = vault.get(workspace_id, str(entry["name"]))
            if plaintext:
                values.append(plaintext)
        return values
    except VaultError:
        return []
