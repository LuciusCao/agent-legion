from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from cryptography.fernet import Fernet

from server.app.agent_broker import AgentExecutionBroker
from server.app.agent_broker.claim_promote import promote_claim
from server.app.agent_broker.code_manifest_config import split_manifest_config
from server.app.jobs import JobQueries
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
                            "connection": {"type": "string", "default": "cms"},
                        },
                    },
                    "config": {
                        "api_token": {"secret_ref": "node:memo:step:api_token"},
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

    resolved, local_snapshot = resolve_dispatch_node_config(
        worker, node, workspace_id, workspace_id, workspace, run_payload
    )

    assert resolved["api_token"] == "workspace-plaintext"
    assert resolved["connection_config"]["token"] == "connection-plaintext"
    local_ok, _, local_document = frozen_node_memo_config(local_snapshot)
    assert local_ok
    assert local_document["config"]["temperature"] == 1.5
    assert local_document["config"]["api_token"]["revision"]
    assert local_document["connection"]["config"]["token"]["revision"]
    assert "workspace-plaintext" not in local_snapshot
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
    _, rotated_snapshot = resolve_dispatch_node_config(
        worker, node, workspace_id, workspace_id, workspace, run_payload
    )
    _, _, rotated_document = frozen_node_memo_config(rotated_snapshot)
    assert rotated_document["config"]["api_token"]["revision"] != previous
    assert frozen_node_memo_config(remote_snapshot)[2] == local_document
    assert "rotated-plaintext" not in rotated_snapshot
    with job_db.read() as conn:
        assert conn.execute("select 1 from executor_leases where id=%s", (lease_id,)).fetchone()
