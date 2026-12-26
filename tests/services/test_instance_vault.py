from __future__ import annotations

from uuid import UUID

import pytest
from cryptography.fernet import Fernet

from server.app.services.instance_vault import InstanceVaultService


@pytest.fixture
def vault(job_db, settings, monkeypatch):
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("AGENT_LEGION_VAULT_MASTER_KEY_FILE", raising=False)
    return InstanceVaultService(job_db.dsn_identity, settings.config)


def test_revision_rotates_on_set_and_delete_recreate_aba(vault) -> None:
    first_revision = vault.set("connection-token", "same-plaintext")
    second_revision = vault.set("connection-token", "same-plaintext")
    vault.delete("connection-token")
    recreated_revision = vault.set("connection-token", "same-plaintext")

    assert len({first_revision, second_revision, recreated_revision}) == 3
    assert UUID(recreated_revision)
    assert vault.get_revision("connection-token") == recreated_revision
    assert vault.get("connection-token") == "same-plaintext"
    assert "same-plaintext" not in {
        first_revision,
        second_revision,
        recreated_revision,
    }


def test_revision_lookup_does_not_decrypt_or_expose_ciphertext(vault, monkeypatch) -> None:
    revision = vault.set("connection-token", "never-log-this")

    def fail_decryption(_settings):
        raise AssertionError("revision lookup must not initialize Fernet")

    monkeypatch.setattr("server.app.services.instance_vault._fernet", fail_decryption)
    assert vault.get_revision("connection-token") == revision
    assert vault.get_revision("missing") is None
    assert revision != "never-log-this"


def test_transactional_set_in_atomically_writes_and_returns_revision(vault, job_db) -> None:
    ciphertext = vault.encrypt("connection-token", "transactional-value")
    with job_db.write() as conn:
        revision = vault.set_in(conn, "connection-token", ciphertext)

    assert UUID(revision)
    assert vault.get_revision("connection-token") == revision
    assert vault.get("connection-token") == "transactional-value"
