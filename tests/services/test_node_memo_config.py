from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from server.app.jobs import JobQueries
from server.app.services import node_memo as memo_module
from server.app.services.connection_adapters import AcquiredToken, ConnectionAdapter
from server.app.services.connection_tokens import ConnectionTokenService
from server.app.services.connections import ConnectionService
from server.app.services.instance_vault import InstanceVaultService
from server.app.services.node_codes import NodeCodeService
from server.app.services.node_execution_config import merge_reserved_execution_schema
from server.app.services.node_memo_config import (
    resolve_memo_dispatch_config,
    resolve_versioned_connection,
    resolve_versioned_connection_tx,
    resolve_versioned_node_config,
)
from server.app.services.node_memo_fingerprint import build_fingerprint
from server.app.services.vault import VaultService
from server.app.workflow_worker.local_dispatch import decide_local_code_dispatch
from server.app.workflows.definition import workflow_definition_from_mapping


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


def _node(workspace_id: str, *, secret: bool = False):
    definition = workflow_definition_from_mapping(
        {
            "key": workspace_id,
            "label": "Memo config identity",
            "nodes": {
                "_start": {"type": "start"},
                "step": {
                    "type": "code",
                    "memoize": True,
                    "outputs": ["out.json"],
                    "config_schema": {
                        "type": "object",
                        "properties": {
                            "value": {"type": "string", **({"secret": True} if secret else {})}
                        },
                    },
                    "config": {"value": "revision-origin"},
                },
            },
            "edges": [{"from": "_start", "to": "step"}],
        }
    )
    return definition.nodes["step"]


def _worker(job_db: JobQueries):
    return SimpleNamespace(
        job_db=job_db,
        settings=SimpleNamespace(config={}),
        state=SimpleNamespace(secret_memo={}),
    )


def _schema(node) -> dict:
    return merge_reserved_execution_schema(node.config_schema)


def _dispatch_cache_entries(worker) -> list:
    return [
        (key, value)
        for key, value in worker.state.secret_memo.items()
        if isinstance(key, tuple) and len(key) == 4 and key[2] == "versioned_dispatch"
    ]


def _config_fingerprint(document: dict) -> str:
    return build_fingerprint(
        workspace_id="memo-config-identity",
        node_key="step",
        code_hash="0" * 64,
        input_refs=(),
        effective_config=document,
        declared_inputs=(),
        expected_outputs=("out.json",),
        capability="",
    ).fingerprint_hash


@pytest.mark.parametrize(
    ("value", "expected"),
    [(float("inf"), "inf"), (-float("inf"), "-inf"), (float("nan"), "nan")],
)
def test_nonfinite_config_keeps_local_dispatch_execution_but_disables_memo(
    job_db: JobQueries, tmp_path, value: float, expected: str
) -> None:
    workspace_id = "memo-config-nonfinite"
    with job_db.write() as conn:
        conn.execute("insert into workspaces(id, name) values (%s, 'Memo')", (workspace_id,))
    node = replace(
        _node(workspace_id),
        config_schema={"type": "object", "properties": {"value": {"type": "number"}}},
        config={"value": value},
    )
    codes = NodeCodeService(job_db.dsn_identity)
    codes.save_draft(
        workspace_id, workspace_id, node.key, "def run(ctx):\n    return None\n", "test"
    )
    codes.publish(workspace_id, workspace_id, node.key)
    worker = _worker(job_db)
    worker.settings.executor_runtime = SimpleNamespace(
        workflows=SimpleNamespace(custom_nodes_enabled=True)
    )
    worker.state.node_code_cache = {}
    failures = []
    worker.leases = SimpleNamespace(fail_without_lease=lambda *args: failures.append(args))

    decision = decide_local_code_dispatch(
        worker,
        {"id": workspace_id, "node_config": {}},
        {"id": "job-nonfinite"},
        node,
        workspace_id,
        tmp_path / "node.log",
    )

    assert decision is not None
    assert failures == []
    assert repr(decision.node_config["value"]) == expected
    audit = json.loads(decision.config_snapshot_json)["_node_memo"]
    assert audit == {"version": 2, "supported": False, "reason": "non_canonical_config"}


def test_canonical_fallback_does_not_hide_programming_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args, **kwargs):
        raise ValueError("injected programming error")

    monkeypatch.setattr(memo_module, "_properties", fail)
    with pytest.raises(ValueError, match="injected programming error") as caught:
        memo_module.build_effective_config_document(
            _schema(_node("memo-config")), {"value": "x"}, {}
        )
    assert type(caught.value) is ValueError


def test_per_pass_cache_does_not_reuse_public_result_after_schema_becomes_secret(
    job_db: JobQueries,
) -> None:
    workspace_id = "memo-config-identity"
    with job_db.write() as conn:
        conn.execute("insert into workspaces(id, name) values (%s, 'Memo')", (workspace_id,))
    worker = _worker(job_db)
    node = _node(workspace_id)
    public_schema = _schema(node)
    secret_schema = _schema(node)
    secret_schema["properties"]["value"] = {
        **secret_schema["properties"]["value"],
        "secret": True,
    }
    effective = {"value": "do-not-leak"}

    _, public_snapshot = resolve_memo_dispatch_config(
        worker,
        node=node,
        config_schema=public_schema,
        effective_config=effective,
        snapshot_json="{}",
        workspace_id=workspace_id,
    )
    secret_config, secret_snapshot = resolve_memo_dispatch_config(
        worker,
        node=node,
        config_schema=secret_schema,
        effective_config=effective,
        snapshot_json="{}",
        workspace_id=workspace_id,
    )

    assert json.loads(public_snapshot)["_node_memo"]["supported"] is True
    assert secret_config == effective
    secret_audit = json.loads(secret_snapshot)["_node_memo"]
    assert secret_audit["supported"] is False
    assert secret_audit["reason"] == "secret_plaintext"
    assert "do-not-leak" not in secret_snapshot
    entries = _dispatch_cache_entries(worker)
    assert len(entries) == 2
    assert "do-not-leak" not in repr([key for key, _ in entries])


def test_per_pass_cache_binds_complete_node_snapshot_beyond_schema_and_key(
    job_db: JobQueries,
) -> None:
    workspace_id = "memo-config-node-origin"
    with job_db.write() as conn:
        conn.execute("insert into workspaces(id, name) values (%s, 'Memo')", (workspace_id,))
    worker = _worker(job_db)
    first_node = _node(workspace_id)
    second_node = replace(first_node, config={"value": "another-revision-origin"})
    schema = _schema(first_node)

    for node in (first_node, second_node):
        resolve_memo_dispatch_config(
            worker,
            node=node,
            config_schema=schema,
            effective_config={"value": "same-effective-value"},
            snapshot_json="{}",
            workspace_id=workspace_id,
        )

    assert len(_dispatch_cache_entries(worker)) == 2


def test_per_pass_cache_binds_effective_config_values(job_db: JobQueries) -> None:
    workspace_id = "memo-config-effective-values"
    with job_db.write() as conn:
        conn.execute("insert into workspaces(id, name) values (%s, 'Memo')", (workspace_id,))
    worker = _worker(job_db)
    node = _node(workspace_id)

    resolved = []
    for value in ("first-effective", "second-effective"):
        config, _ = resolve_memo_dispatch_config(
            worker,
            node=node,
            config_schema=_schema(node),
            effective_config={"value": value},
            snapshot_json="{}",
            workspace_id=workspace_id,
        )
        resolved.append(config)

    assert resolved == [{"value": "first-effective"}, {"value": "second-effective"}]
    assert len(_dispatch_cache_entries(worker)) == 2


def test_per_pass_cache_binds_connection_default_and_execution_identity(
    job_db: JobQueries, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("AGENT_LEGION_VAULT_MASTER_KEY_FILE", raising=False)
    workspace_id = "memo-config-connection-default"
    with job_db.write() as conn:
        conn.execute("insert into workspaces(id, name) values (%s, 'Memo')", (workspace_id,))
    connections = ConnectionService(job_db, {})
    for key, host in (("cms-first", "first.invalid"), ("cms-second", "second.invalid")):
        connections.create(
            key,
            "static_bearer",
            key,
            {"base_url": f"https://{host}", "token": f"{key}-plaintext"},
        )
    worker = _worker(job_db)
    nodes = []
    for key in ("cms-first", "cms-second"):
        node = _node(workspace_id)
        nodes.append(
            replace(
                node,
                config_schema={
                    **node.config_schema,
                    "properties": {
                        **node.config_schema["properties"],
                        "connection": {"type": "string", "default": key},
                    },
                },
            )
        )

    resolved = []
    snapshots = []
    for node in nodes:
        config, snapshot = resolve_memo_dispatch_config(
            worker,
            node=node,
            config_schema=_schema(node),
            effective_config={"value": "same-effective-value"},
            snapshot_json="{}",
            workspace_id=workspace_id,
        )
        resolved.append(config)
        snapshots.append(snapshot)

    assert resolved[0]["connection_config"]["base_url"] == "https://first.invalid"
    assert resolved[1]["connection_config"]["base_url"] == "https://second.invalid"
    assert json.loads(snapshots[0])["_node_memo"]["effective_config"]["connection"]["key"] == (
        "cms-first"
    )
    assert json.loads(snapshots[1])["_node_memo"]["effective_config"]["connection"]["key"] == (
        "cms-second"
    )
    assert len(_dispatch_cache_entries(worker)) == 2
    assert "cms-first-plaintext" not in snapshots[0]
    assert "cms-second-plaintext" not in snapshots[1]


def test_unknown_execution_values_fail_memo_closed_instead_of_colliding(
    job_db: JobQueries,
) -> None:
    workspace_id = "memo-config-unknown"
    with job_db.write() as conn:
        conn.execute("insert into workspaces(id, name) values (%s, 'Memo')", (workspace_id,))
    node = _node(workspace_id)

    first = resolve_versioned_node_config(
        job_db,
        {},
        node=node,
        config_schema=_schema(node),
        effective_config={"legacy_key": "first"},
        workspace_id=workspace_id,
    )
    second = resolve_versioned_node_config(
        job_db,
        {},
        node=node,
        config_schema=_schema(node),
        effective_config={"legacy_key": "second"},
        workspace_id=workspace_id,
    )

    assert first.config == {"legacy_key": "first"}
    assert second.config == {"legacy_key": "second"}
    for audit, plaintext in ((first.audit, "first"), (second.audit, "second")):
        assert audit["supported"] is False
        assert audit["reason"] == "unscoped_config"
        assert plaintext not in json.dumps(audit)


def test_unmarked_secret_ref_binds_execution_value_to_each_immutable_revision(
    job_db: JobQueries, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("AGENT_LEGION_VAULT_MASTER_KEY_FILE", raising=False)
    workspace_id = "memo-config-unmarked-secret"
    with job_db.write() as conn:
        conn.execute("insert into workspaces(id, name) values (%s, 'Memo')", (workspace_id,))
    node = _node(workspace_id)
    vault = VaultService(job_db, {})
    first_revision = vault.set(workspace_id, "legacy-token", "first-plaintext")["revision"]
    effective = {"value": {"secret_ref": "legacy-token"}}

    first = resolve_versioned_node_config(
        job_db,
        {},
        node=node,
        config_schema=_schema(node),
        effective_config=effective,
        workspace_id=workspace_id,
    )
    second_revision = vault.set(workspace_id, "legacy-token", "second-plaintext")["revision"]
    second = resolve_versioned_node_config(
        job_db,
        {},
        node=node,
        config_schema=_schema(node),
        effective_config=effective,
        workspace_id=workspace_id,
    )

    assert first.config == {"value": "first-plaintext"}
    assert second.config == {"value": "second-plaintext"}
    first_document = first.audit["effective_config"]
    second_document = second.audit["effective_config"]
    assert first_document["config"]["value"] == {
        "secret_ref": "legacy-token",
        "revision": first_revision,
    }
    assert second_document["config"]["value"] == {
        "secret_ref": "legacy-token",
        "revision": second_revision,
    }
    assert _config_fingerprint(first_document) != _config_fingerprint(second_document)
    assert "first-plaintext" not in json.dumps(first.audit)
    assert "second-plaintext" not in json.dumps(second.audit)


def test_caller_legacy_connection_config_is_execution_visible_but_memo_unsupported(
    job_db: JobQueries, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("AGENT_LEGION_VAULT_MASTER_KEY_FILE", raising=False)
    workspace_id = "memo-caller-connection-config"
    with job_db.write() as conn:
        conn.execute("insert into workspaces(id, name) values (%s, 'Memo')", (workspace_id,))
    node = _node(workspace_id)
    vault = VaultService(job_db, {})
    vault.set(workspace_id, "connection-config-token", "first-connection-plaintext")
    effective = {"connection_config": {"secret_ref": "connection-config-token"}}

    first = resolve_versioned_node_config(
        job_db,
        {},
        node=node,
        config_schema=_schema(node),
        effective_config=effective,
        workspace_id=workspace_id,
    )
    vault.set(workspace_id, "connection-config-token", "second-connection-plaintext")
    second = resolve_versioned_node_config(
        job_db,
        {},
        node=node,
        config_schema=_schema(node),
        effective_config=effective,
        workspace_id=workspace_id,
    )

    assert first.config == {"connection_config": "first-connection-plaintext"}
    assert second.config == {"connection_config": "second-connection-plaintext"}
    for audit, plaintext in (
        (first.audit, "first-connection-plaintext"),
        (second.audit, "second-connection-plaintext"),
    ):
        assert audit["supported"] is False
        assert audit["reason"] == "unscoped_config"
        assert "effective_config" not in audit
        assert plaintext not in json.dumps(audit)


def test_connection_secret_ref_outside_adapter_keys_binds_revision_without_plaintext_audit(
    job_db: JobQueries, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("AGENT_LEGION_VAULT_MASTER_KEY_FILE", raising=False)
    stored = {
        "base_url": "https://service.invalid",
        "token": {"secret_ref": "adapter-token"},
        "legacy": {"secret_ref": "legacy-connection-value"},
    }
    with job_db.write() as conn:
        conn.execute("insert into workspaces(id, name) values ('memo-connection-revision', 'Memo')")
        conn.execute(
            "insert into external_connections(key, type, display_name, config_json)"
            " values ('cms', 'static_bearer', 'CMS', %s)",
            (json.dumps(stored),),
        )
    vault = InstanceVaultService(job_db, {})
    vault.set("adapter-token", "adapter-plaintext")
    first_revision = vault.set("legacy-connection-value", "first-connection-plaintext")
    adapter = ConnectionAdapter(
        type="static_bearer",
        description="test",
        required_config_keys=(),
        secret_keys=("token",),
        authenticate=lambda config, secrets: AcquiredToken(secrets["token"], None),
        probe=lambda config, secrets: "ok",
    )
    monkeypatch.setattr(ConnectionService, "_adapter", lambda self, type_name: adapter)
    tokens = ConnectionTokenService(job_db, {})

    first = resolve_versioned_connection(job_db, tokens, "cms", "memo-connection-revision")
    second_revision = vault.set("legacy-connection-value", "second-connection-plaintext")
    second = resolve_versioned_connection(job_db, tokens, "cms", "memo-connection-revision")

    assert first.public_config["legacy"] == "first-connection-plaintext"
    assert second.public_config["legacy"] == "second-connection-plaintext"
    assert first.document["config"]["legacy"] == {
        "secret_ref": "legacy-connection-value",
        "revision": first_revision,
    }
    assert second.document["config"]["legacy"]["revision"] == second_revision
    first_document = {
        "config": {},
        "connection": first.document,
        "identity_provenance": "versioned_resolver_v2",
    }
    second_document = {
        "config": {},
        "connection": second.document,
        "identity_provenance": "versioned_resolver_v2",
    }
    assert _config_fingerprint(first_document) != _config_fingerprint(second_document)
    assert "first-connection-plaintext" not in json.dumps(first.document)
    assert "second-connection-plaintext" not in json.dumps(second.document)
