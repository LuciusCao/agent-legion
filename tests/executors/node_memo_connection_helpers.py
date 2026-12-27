from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

from server.app.agent_broker import AgentExecutionBroker, AgentExecutionRequest
from server.app.agent_broker.claim_scan import AgentClaim
from server.app.agent_broker.code_manifest_config import (
    resolve_code_manifest_config,
    split_manifest_config,
)
from server.app.agent_control.registry import AgentWorkerRegistry
from server.app.executors.leases import ExecutorLeaseRepository
from server.app.executors.models import ClaimedExecution, LeaseClaimRequest
from server.app.jobs import JobQueries
from server.app.services.connections import ConnectionService
from server.app.services.node_codes import NodeCodeService
from server.app.services.node_config import dispatch_config_resolution
from server.app.services.node_execution_config import (
    merge_reserved_execution_schema,
    node_config_reserved_defaults,
)
from server.app.services.node_memo import frozen_node_memo_config
from server.app.services.node_memo_fingerprint import build_fingerprint
from server.app.workflow_worker.dispatch_config import resolve_dispatch_node_config
from server.app.workflows.definition import workflow_definition_from_mapping
from server.app.workflows.revision_format import serialize_definition
from tests.executors.node_memo_store_helpers import MemoCase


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
                            "connection": {"type": "string", "default": "cms"},
                        },
                    },
                    "config": {"connection": "cms"},
                },
            },
            "edges": [{"from": "_start", "to": "step"}],
        }
    )


def _seed_workspace(job_db: JobQueries, workspace_id: str) -> None:
    with job_db.write() as conn:
        conn.execute("insert into workspaces(id, name) values (%s, 'Memo')", (workspace_id,))
    ConnectionService(job_db, {}).create(
        "cms",
        "static_bearer",
        "CMS",
        {
            "base_url": "https://service.invalid",
            "token": "connection-plaintext",
            "nonce": "stored-nonce",
            "client_params": {"stored": "value"},
        },
    )


def _job_and_code(job_db: JobQueries, tmp_path: Path, workspace_id: str, code: str, job_id: str):
    node = _definition(workspace_id).nodes["step"]
    snapshot = serialize_definition(_definition(workspace_id))
    with job_db.write() as conn:
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id,"
            " workflow_definition_snapshot_json, frozen_config_json)"
            " values (%s, %s, 'test', %s, %s, '{}')",
            (job_id, workspace_id, job_id, snapshot),
        )
        conn.execute(
            "insert into job_nodes(job_id, node_key, status) values (%s, 'step', 'pending')",
            (job_id,),
        )
    service = NodeCodeService(job_db.dsn_identity)
    service.save_draft(workspace_id, workspace_id, "step", code, "test")
    service.publish(workspace_id, workspace_id, "step")
    return node, snapshot


def _local_case(
    job_db: JobQueries, tmp_path: Path, workspace_id: str, code: str, job_id: str
) -> MemoCase:
    node, _ = _job_and_code(job_db, tmp_path, workspace_id, code, job_id)
    worker = SimpleNamespace(
        job_db=job_db,
        settings=SimpleNamespace(config={}),
        state=SimpleNamespace(secret_memo={}),
    )
    payload = {"node_config": {"step": dict(node.config)}}
    resolved, snapshot = resolve_dispatch_node_config(
        worker, node, workspace_id, workspace_id, {"id": workspace_id}, payload
    )
    repo = ExecutorLeaseRepository(job_db, data_dir=tmp_path)
    claimed = repo.try_claim(
        LeaseClaimRequest(
            executor_id="code",
            global_capacity=10,
            workspace_id=workspace_id,
            job_id=job_id,
            workflow_key=workspace_id,
            node_key="step",
            capability="",
            local_node_limit=None,
            lease_ttl_seconds=60,
            log_path=str(tmp_path / "logs" / "node.log"),
            config_snapshot_json=snapshot,
            agent_definition_hash=hashlib.sha256(code.encode()).hexdigest(),
        )
    )
    assert claimed is not None
    return MemoCase(repo, job_db, workspace_id, job_id, node, claimed, resolved, ())


def _remote_request(
    job_db: JobQueries, tmp_path: Path, workspace_id: str, code: str, job_id: str
) -> tuple[AgentExecutionBroker, str]:
    node, snapshot = _job_and_code(job_db, tmp_path, workspace_id, code, job_id)
    schema = merge_reserved_execution_schema(node.config_schema)
    payload = {"node_config": {"step": dict(node.config)}}
    unresolved, _ = dispatch_config_resolution(
        schema,
        node,
        workspace_id,
        {"id": workspace_id},
        payload,
        node_config_reserved_defaults(node.config),
        decide=False,
    )
    config, secret_config = split_manifest_config(schema, unresolved)
    broker = AgentExecutionBroker(job_db, data_dir=tmp_path, job_db=job_db)
    execution_id = broker.enqueue(
        AgentExecutionRequest(
            workspace_id=workspace_id,
            job_id=job_id,
            workflow_key=workspace_id,
            node_key="step",
            agent_id="",
            agent_definition_hash=hashlib.sha256(code.encode()).hexdigest(),
            manifest={
                "kind": "code",
                "workspace_id": workspace_id,
                "job_id": job_id,
                "node_key": "step",
                "code_hash": hashlib.sha256(code.encode()).hexdigest(),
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
    return broker, execution_id


def _remote_case(
    broker: AgentExecutionBroker, tmp_path: Path, claim: AgentClaim, code: str
) -> MemoCase:
    response = resolve_code_manifest_config(claim.manifest, broker.job_db, {})
    claimed = ClaimedExecution(
        lease_id=claim.lease_id,
        execution_id=claim.execution_id,
        node_run_id=claim.node_run_id,
        executor_id="code",
        workspace_id=claim.workspace_id,
        job_id=claim.job_id,
        workflow_key=claim.workspace_id,
        node_key=claim.node_key,
        capability="",
        log_path=str(tmp_path / "logs" / "node.log"),
    )
    node = _definition(claim.workspace_id).nodes["step"]
    repo = ExecutorLeaseRepository(broker.job_db, data_dir=tmp_path)
    return MemoCase(
        repo,
        broker.job_db,
        claim.workspace_id,
        claim.job_id,
        node,
        claimed,
        response["config"],
        (),
    )


def _fingerprint(case: MemoCase, code: str) -> str:
    with case.job_db.read() as conn:
        row = conn.execute(
            "select config_snapshot_json from node_runs where id=%s", (case.claimed.node_run_id,)
        ).fetchone()
    supported, _, document = frozen_node_memo_config(row["config_snapshot_json"])
    assert supported
    return build_fingerprint(
        workspace_id=case.workspace_id,
        node_key="step",
        code_hash=hashlib.sha256(code.encode()).hexdigest(),
        input_refs=(),
        effective_config=document,
        declared_inputs=(),
        expected_outputs=("out.json",),
        capability="",
    ).fingerprint_hash


def _register_worker(job_db: JobQueries) -> None:
    AgentWorkerRegistry(job_db.dsn_identity).issue_token(
        worker_id="worker",
        name="worker",
        runtimes=["pi"],
        capabilities=["step"],
        max_concurrency=2,
        max_code_concurrency=3,
        protocol_version=2,
    )
