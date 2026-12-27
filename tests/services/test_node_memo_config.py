from __future__ import annotations

import json

import pytest
from cryptography.fernet import Fernet

from server.app.jobs import JobQueries
from server.app.services.connection_adapters import AcquiredToken, ConnectionAdapter
from server.app.services.connection_tokens import ConnectionTokenService
from server.app.services.connections import ConnectionService
from server.app.services.instance_vault import InstanceVaultService
from server.app.services.node_memo_config import (
    resolve_versioned_connection,
    resolve_versioned_connection_tx,
)


@pytest.mark.parametrize("mode", ["local", "remote"])
def test_prepared_connection_reuses_complete_instance_secret_pair(
    job_db: JobQueries, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("AGENT_LEGION_VAULT_MASTER_KEY_FILE", raising=False)
    stored = {
        "first": {"secret_ref": "shared"},
        "other": {"secret_ref": "other"},
        "second": {"secret_ref": "shared"},
        "base_url": "https://service.invalid",
    }
    with job_db.write() as conn:
        conn.execute("insert into workspaces(id, name) values ('memo-instance', 'Memo')")
        conn.execute(
            "insert into external_connections(key, type, display_name, config_json)"
            " values ('cms', 'static_bearer', 'CMS', %s)",
            (json.dumps(stored),),
        )
    vault = InstanceVaultService(job_db, {})
    shared_revision = vault.set("shared", "shared-old")
    other_revision = vault.set("other", "other-value")
    adapter = ConnectionAdapter(
        type="static_bearer",
        description="test",
        required_config_keys=(),
        secret_keys=("first", "second", "other"),
        authenticate=lambda config, secrets: AcquiredToken(secrets["first"], None),
        probe=lambda config, secrets: "ok",
    )
    monkeypatch.setattr(ConnectionService, "_adapter", lambda self, type_name: adapter)
    original_get = InstanceVaultService.get_versioned
    reads = []

    def rotate_after_first_read(self, name):
        reads.append(name)
        secret = original_get(self, name)
        if name == "shared" and reads.count(name) == 1:
            InstanceVaultService(self._dsn, self._settings_config).set(name, "shared-new")
        return secret

    monkeypatch.setattr(InstanceVaultService, "get_versioned", rotate_after_first_read)
    tokens = ConnectionTokenService(job_db, {})
    if mode == "local":
        prepared = resolve_versioned_connection(job_db, tokens, "cms", "memo-instance")
        assert reads == ["shared", "other"]
    else:
        with job_db.read() as conn:
            prepared = resolve_versioned_connection_tx(conn, job_db, tokens, "cms", "memo-instance")
        assert reads == []

    assert prepared.secrets == {
        "first": "shared-old",
        "second": "shared-old",
        "other": "other-value",
    }
    assert prepared.document["config"]["first"]["revision"] == shared_revision
    assert prepared.document["config"]["second"]["revision"] == shared_revision
    assert prepared.document["config"]["other"]["revision"] == other_revision
    assert prepared.public_config == {"base_url": "https://service.invalid"}
    audit_text = json.dumps(prepared.document)
    assert "shared-old" not in audit_text
    assert "shared-new" not in audit_text
    assert "other-value" not in audit_text
    if mode == "local":
        assert vault.get("shared") == "shared-new"
