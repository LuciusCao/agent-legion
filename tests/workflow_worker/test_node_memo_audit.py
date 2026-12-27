from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from cryptography.fernet import Fernet

from server.app.agent_broker import AgentExecutionBroker, AgentExecutionRequest
from server.app.agent_broker.claim_batch import claim_batch
from server.app.agent_broker.claim_promote import promote_claim
from server.app.agent_broker.code_manifest_config import (
    resolve_code_manifest_config,
    split_manifest_config,
)
from server.app.agent_control.registry import AgentWorkerRegistry
from server.app.jobs import JobQueries
from server.app.services import node_memo_config as memo_config
from server.app.services.connection_tokens import ConnectionTokenService
from server.app.services.connections import ConnectionService
from server.app.services.node_config import dispatch_config_resolution
from server.app.services.node_execution_config import (
    merge_reserved_execution_schema,
    node_config_reserved_defaults,
)
from server.app.services.node_memo import attach_remote_node_memo_audit, frozen_node_memo_config
from server.app.services.vault import VaultService
from server.app.workflow_worker.dispatch_config import resolve_dispatch_node_config
from server.app.workflows.definition import workflow_definition_from_mapping
from server.app.workflows.revision_format import serialize_definition


def _definition(workspace_id: str):
    return workflow_definition_from_mapping(
        {
            "key": workspace_id,
            "label": "Memo",
            "nodes": {
                "_start": {"type": "start"},
                "step": {
                    "type": "code",
                    "memoize": True,
                    "outputs": ["out.json"],
                    "config_schema": {
                        "type": "object",
                        "properties": {
                            "language": {"type": "string", "default": "zh"},
                            "temperature": {
                                "type": "number",
                                "default": 1.0,
                                "runtime_mutable": True,
                            },
                            "api_token": {"type": "string", "secret": True},
                            "api_token_copy": {"type": "string", "secret": True},
                            "other_api_token": {"type": "string", "secret": True},
                            "connection": {"type": "string", "default": "cms"},
                        },
                    },
                    "config": {
                        "api_token": {"secret_ref": "node:memo:step:api_token"},
                        "api_token_copy": {"secret_ref": "node:memo:step:api_token"},
                        "other_api_token": {"secret_ref": "node:memo:step:other_api_token"},
                        "connection": "cms",
                    },
                },
            },
            "edges": [{"from": "_start", "to": "step"}],
        }
    )


def _seed(job_db: JobQueries, workspace_id: str) -> None:
    with job_db.write() as conn:
        conn.execute("insert into workspaces(id, name) values (%s, 'Memo')", (workspace_id,))
    vault = VaultService(job_db, {})
    vault.set(workspace_id, "node:memo:step:api_token", "workspace-plaintext")
    vault.set(workspace_id, "node:memo:step:other_api_token", "other-workspace-plaintext")
    ConnectionService(job_db, {}).create(
        "cms",
        "static_bearer",
        "CMS",
        {"base_url": "https://service.invalid", "token": "connection-plaintext"},
    )


def test_local_and_remote_claim_freeze_identical_secret_safe_execution_identity(
    job_db: JobQueries, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", Fernet.generate_key().decode())
    workspace_id = "memo-audit"
    _seed(job_db, workspace_id)
    definition = _definition(workspace_id)
    node = definition.nodes["step"]
    schema = merge_reserved_execution_schema(node.config_schema)
    workspace = {
        "id": workspace_id,
        "node_config": {workspace_id: {"step": {"temperature": 1.5}}},
    }
    run_payload = {"node_config": {"step": dict(node.config)}}
    snapshot = serialize_definition(definition)
    with job_db.write() as conn:
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id,"
            " workflow_definition_snapshot_json, frozen_config_json)"
            " values ('remote-job', %s, 'test', 'remote-job', %s, %s)",
            (workspace_id, snapshot, json.dumps(run_payload["node_config"])),
        )
    worker = SimpleNamespace(
        job_db=job_db,
        settings=SimpleNamespace(config={}),
        state=SimpleNamespace(secret_memo={}),
    )

    original_get = VaultService.get_versioned
    reads = []

    def rotate_between_repeated_reads(self, secret_workspace_id, name):
        reads.append(name)
        if name == "node:memo:step:api_token" and reads.count(name) == 2:
            VaultService(self._dsn, self._settings_config).set(
                secret_workspace_id, name, "between-fields-plaintext"
            )
        return original_get(self, secret_workspace_id, name)

    monkeypatch.setattr(VaultService, "get_versioned", rotate_between_repeated_reads)
    resolved, local_snapshot = resolve_dispatch_node_config(
        worker, node, workspace_id, workspace_id, workspace, run_payload
    )
    monkeypatch.setattr(VaultService, "get_versioned", original_get)

    assert reads.count("node:memo:step:api_token") == 1
    assert reads.count("node:memo:step:other_api_token") == 1
    assert resolved["api_token"] == "workspace-plaintext"
    assert resolved["api_token_copy"] == "workspace-plaintext"
    assert resolved["other_api_token"] == "other-workspace-plaintext"
    assert resolved["connection_config"]["token"] == "connection-plaintext"
    local_ok, _, local_document = frozen_node_memo_config(local_snapshot)
    assert local_ok
    assert local_document["config"]["temperature"] == 1.5
    assert local_document["config"]["api_token"]["revision"]
    assert (
        local_document["config"]["api_token_copy"]["revision"]
        == local_document["config"]["api_token"]["revision"]
    )
    assert local_document["config"]["other_api_token"]["revision"]
    assert local_document["connection"]["config"]["token"]["revision"]
    assert "workspace-plaintext" not in local_snapshot
    assert "other-workspace-plaintext" not in local_snapshot
    assert "between-fields-plaintext" not in local_snapshot
    assert "connection-plaintext" not in local_snapshot
    assert "ciphertext" not in local_snapshot

    unresolved, _ = dispatch_config_resolution(
        schema,
        node,
        workspace_id,
        workspace,
        run_payload,
        node_config_reserved_defaults(node.config),
        decide=False,
    )
    config, secret_config = split_manifest_config(schema, unresolved)
    broker = AgentExecutionBroker(job_db, data_dir=tmp_path, job_db=job_db)
    manifest = {
        "kind": "code",
        "execution_id": "remote-execution",
        "workspace_id": workspace_id,
        "job_id": "remote-job",
        "node_key": "step",
        "log_path": "logs/remote.log",
        "config_schema": schema,
        "config": config,
        "secret_config": secret_config,
    }
    selected = {
        "execution_id": "remote-execution",
        "workspace_id": workspace_id,
        "job_id": "remote-job",
        "node_key": "step",
        "agent_id": "",
        "agent_definition_hash": "0" * 64,
        "queued_at": datetime.now(UTC),
        "job_definition_snapshot_json": snapshot,
    }
    with job_db.write() as conn:
        lease_id, _ = promote_claim(
            broker, conn, "worker", selected, manifest, "code", execution_generation=0
        )
    with job_db.read() as conn:
        run = conn.execute(
            "select config_snapshot_json from node_runs where job_id='remote-job'"
        ).fetchone()
        raw_secret = conn.execute(
            "select ciphertext from workspace_secrets where workspace_id=%s",
            (workspace_id,),
        ).fetchone()
    remote_snapshot = run["config_snapshot_json"]
    remote_ok, _, remote_document = frozen_node_memo_config(remote_snapshot)
    assert remote_ok
    assert remote_document == local_document
    assert "workspace-plaintext" not in remote_snapshot
    assert "connection-plaintext" not in remote_snapshot
    assert str(raw_secret["ciphertext"]) not in remote_snapshot

    _, quality_local_snapshot = resolve_dispatch_node_config(
        worker,
        node,
        workspace_id,
        workspace_id,
        workspace,
        {**run_payload, "quality_replay": {"replay_id": "quality-1"}},
    )
    assert "_node_memo" not in json.loads(quality_local_snapshot)
    with job_db.write() as conn:
        conn.execute(
            "insert into runs(id, workspace_id, source_kind, frozen_pins_json)"
            " values ('quality-run', %s, 'quality', %s)",
            (workspace_id, json.dumps({"quality_replay": {"replay_id": "quality-1"}})),
        )
        conn.execute("update jobs set run_id='quality-run' where id='remote-job'")
        quality_remote_snapshot = attach_remote_node_memo_audit(
            conn, selected, manifest, "code", "{}"
        )
    assert "_node_memo" not in json.loads(quality_remote_snapshot)

    vault = VaultService(job_db, {})
    previous = local_document["config"]["api_token"]["revision"]
    vault.set(workspace_id, "node:memo:step:api_token", "rotated-plaintext")
    stale_resolved, stale_snapshot = resolve_dispatch_node_config(
        worker, node, workspace_id, workspace_id, workspace, run_payload
    )
    _, _, stale_document = frozen_node_memo_config(stale_snapshot)
    assert stale_resolved["api_token"] == "workspace-plaintext"
    assert stale_resolved["api_token_copy"] == "workspace-plaintext"
    assert stale_document["config"]["api_token"]["revision"] == previous
    assert stale_document["config"]["api_token_copy"]["revision"] == previous
    worker.state.secret_memo.clear()
    rotated_resolved, rotated_snapshot = resolve_dispatch_node_config(
        worker, node, workspace_id, workspace_id, workspace, run_payload
    )
    _, _, rotated_document = frozen_node_memo_config(rotated_snapshot)
    assert rotated_resolved["api_token"] == "rotated-plaintext"
    assert rotated_resolved["api_token_copy"] == "rotated-plaintext"
    assert rotated_document["config"]["api_token"]["revision"] != previous
    assert rotated_document["config"]["api_token_copy"]["revision"] != previous
    assert frozen_node_memo_config(remote_snapshot)[2] == local_document
    assert "rotated-plaintext" not in rotated_snapshot

    vault.set(workspace_id, "node:memo:step:api_token", "response-rotated")
    ConnectionService(job_db, {}).update(
        "cms", config={"base_url": "https://service.invalid", "token": "response-rotated"}
    )
    refreshed = ConnectionTokenService(job_db, {}).runtime_config("cms")
    assert refreshed["token"] == "response-rotated"

    def latest_values_must_not_be_read(*args, **kwargs):
        raise AssertionError("response resolved latest config instead of the claim preparation")

    monkeypatch.setattr(VaultService, "resolve_secret_refs", latest_values_must_not_be_read)
    monkeypatch.setattr(ConnectionService, "_resolved", latest_values_must_not_be_read)
    response = resolve_code_manifest_config(manifest, job_db, {})
    assert response["config"]["api_token"] == "workspace-plaintext"
    assert response["config"]["api_token_copy"] == "workspace-plaintext"
    assert response["config"]["other_api_token"] == "other-workspace-plaintext"
    assert response["config"]["connection_config"]["token"] == "connection-plaintext"
    assert "_memo_execution_resolution" not in response
    assert "secret_config" not in response
    assert frozen_node_memo_config(remote_snapshot)[2] == local_document
    tokens = ConnectionTokenService(job_db, {})
    assert tokens._read_valid("cms") == "response-rotated"
    with job_db.write() as conn:
        conn.execute("delete from connection_tokens where connection_key='cms'")
    second_response = resolve_code_manifest_config(manifest, job_db, {})
    assert second_response["config"]["connection_config"]["token"] == "connection-plaintext"
    assert tokens._read_valid("cms") is None
    with job_db.read() as conn:
        assert conn.execute("select 1 from executor_leases where id=%s", (lease_id,)).fetchone()


def test_batch_claim_prepares_independent_execution_configs(
    job_db: JobQueries, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", Fernet.generate_key().decode())
    workspaces = ("memo-batch-a", "memo-batch-b")
    plaintexts = {"memo-batch-a": "secret-a", "memo-batch-b": "secret-b"}
    for index, workspace_id in enumerate(workspaces):
        if index == 0:
            _seed(job_db, workspace_id)
        else:
            with job_db.write() as conn:
                conn.execute(
                    "insert into workspaces(id, name) values (%s, 'Memo')", (workspace_id,)
                )
        VaultService(job_db, {}).set(
            workspace_id, "node:memo:step:api_token", plaintexts[workspace_id]
        )
        VaultService(job_db, {}).set(
            workspace_id, "node:memo:step:other_api_token", f"other-{workspace_id}"
        )
    broker = AgentExecutionBroker(job_db, data_dir=tmp_path, job_db=job_db)
    for workspace_id in workspaces:
        definition = _definition(workspace_id)
        node = definition.nodes["step"]
        schema = merge_reserved_execution_schema(node.config_schema)
        run_payload = {"node_config": {"step": dict(node.config)}}
        unresolved, _ = dispatch_config_resolution(
            schema,
            node,
            workspace_id,
            {"id": workspace_id},
            run_payload,
            node_config_reserved_defaults(node.config),
            decide=False,
        )
        config, secret_config = split_manifest_config(schema, unresolved)
        job_id = f"job-{workspace_id}"
        with job_db.write() as conn:
            conn.execute(
                "insert into jobs(id, workspace_id, source_type, source_id,"
                " workflow_definition_snapshot_json, frozen_config_json)"
                " values (%s, %s, 'test', %s, %s, %s)",
                (
                    job_id,
                    workspace_id,
                    job_id,
                    serialize_definition(definition),
                    json.dumps(run_payload["node_config"]),
                ),
            )
            conn.execute("insert into job_nodes(job_id, node_key) values (%s, 'step')", (job_id,))
        execution_id = broker.enqueue(
            AgentExecutionRequest(
                workspace_id=workspace_id,
                job_id=job_id,
                workflow_key=workspace_id,
                node_key="step",
                agent_id="",
                agent_definition_hash="0" * 64,
                manifest={
                    "kind": "code",
                    "workspace_id": workspace_id,
                    "job_id": job_id,
                    "node_key": "step",
                    "code_hash": "0" * 64,
                    "log_path": f"logs/{job_id}.log",
                    "config_schema": schema,
                    "config": config,
                    "secret_config": secret_config,
                    "expected_outputs": ["out.json"],
                },
                kind="code",
            )
        )
        assert execution_id is not None
    AgentWorkerRegistry(job_db.dsn_identity).issue_token(
        worker_id="worker",
        name="worker",
        runtimes=["pi"],
        capabilities=["step"],
        max_concurrency=1,
        max_code_concurrency=2,
        protocol_version=2,
    )
    revisions = {
        workspace_id: VaultService(job_db, {}).get_revision(
            workspace_id, "node:memo:step:api_token"
        )
        for workspace_id in workspaces
    }

    claims = claim_batch(broker, "worker", None, None, limit=2)
    assert len(claims) == 2
    for workspace_id in workspaces:
        VaultService(job_db, {}).set(
            workspace_id, "node:memo:step:api_token", f"rotated-{workspace_id}"
        )
    ConnectionService(job_db, {}).update(
        "cms", config={"base_url": "https://service.invalid", "token": "rotated"}
    )
    refreshed = ConnectionTokenService(job_db, {}).runtime_config("cms")
    assert refreshed["token"] == "rotated"

    def latest_values_must_not_be_read(*args, **kwargs):
        raise AssertionError("batch response resolved latest config")

    monkeypatch.setattr(VaultService, "resolve_secret_refs", latest_values_must_not_be_read)
    monkeypatch.setattr(ConnectionService, "_resolved", latest_values_must_not_be_read)
    for claim in claims:
        response = resolve_code_manifest_config(claim.manifest, job_db, {})
        workspace_id = claim.workspace_id
        assert response["config"]["api_token"] == plaintexts[workspace_id]
        assert response["config"]["api_token_copy"] == plaintexts[workspace_id]
        assert response["config"]["other_api_token"] == f"other-{workspace_id}"
        assert response["config"]["connection_config"]["token"] == "connection-plaintext"
        assert "_memo_execution_resolution" not in response
        with job_db.read() as conn:
            row = conn.execute(
                "select config_snapshot_json from node_runs where job_id=%s",
                (claim.job_id,),
            ).fetchone()
        snapshot = row["config_snapshot_json"]
        assert plaintexts[workspace_id] not in snapshot
        assert f"other-{workspace_id}" not in snapshot
        assert f"rotated-{workspace_id}" not in snapshot
        supported, _, document = frozen_node_memo_config(snapshot)
        assert supported
        assert document["config"]["api_token"]["revision"] == revisions[workspace_id]
        assert document["config"]["api_token_copy"]["revision"] == revisions[workspace_id]
        assert document["config"]["other_api_token"]["revision"]
    tokens = ConnectionTokenService(job_db, {})
    assert tokens._read_valid("cms") == "rotated"
    with job_db.write() as conn:
        conn.execute("delete from connection_tokens where connection_key='cms'")
    old_response = resolve_code_manifest_config(claims[0].manifest, job_db, {})
    assert old_response["config"]["connection_config"]["token"] == "connection-plaintext"
    assert tokens._read_valid("cms") is None


def test_per_pass_cache_reuses_values_but_attaches_current_timeout_audit(
    job_db: JobQueries, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", Fernet.generate_key().decode())
    workspace_id = "memo-timeout-audit"
    _seed(job_db, workspace_id)
    node = _definition(workspace_id).nodes["step"]
    worker = SimpleNamespace(
        job_db=job_db,
        settings=SimpleNamespace(config={}),
        state=SimpleNamespace(secret_memo={}),
    )
    run_payload = {"node_config": {"step": dict(node.config)}}
    base_workspace = {
        "id": workspace_id,
        "node_config": {workspace_id: {"step": {"temperature": 1.5}}},
    }
    override_workspace = {
        "id": workspace_id,
        "node_config": {workspace_id: {"step": {"temperature": 1.5, "timeout_seconds": 600}}},
    }
    original = memo_config.resolve_versioned_node_config
    calls = 0

    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(memo_config, "resolve_versioned_node_config", counted)

    first_config, first_snapshot = resolve_dispatch_node_config(
        worker, node, workspace_id, workspace_id, base_workspace, run_payload
    )
    second_config, second_snapshot = resolve_dispatch_node_config(
        worker, node, workspace_id, workspace_id, override_workspace, run_payload
    )

    assert calls == 1
    assert first_config == second_config
    first_timeout = json.loads(first_snapshot)["_config_resolution"]["timeout_seconds"]
    second_timeout = json.loads(second_snapshot)["_config_resolution"]["timeout_seconds"]
    assert first_timeout == {"value": 600, "source": "platform_default"}
    assert second_timeout == {"value": 600, "source": "workspace_override"}
    assert frozen_node_memo_config(first_snapshot)[2] == frozen_node_memo_config(second_snapshot)[2]
