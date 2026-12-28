from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path

from server.app.executors.leases import ExecutorLeaseRepository
from server.app.executors.models import ClaimedExecution, ExecutionResult, LeaseClaimRequest
from server.app.jobs import JobQueries
from server.app.services.node_codes import NodeCodeService
from server.app.services.node_execution_config import merge_reserved_execution_schema
from server.app.services.node_memo import (
    attach_node_memo_audit,
    build_effective_config_document,
    freeze_node_memo_audit,
)
from server.app.services.node_memo_fingerprint import build_fingerprint
from server.app.services.vault import VaultService
from server.app.workflows.definition import workflow_definition_from_mapping
from server.app.workflows.revision_format import serialize_definition
from workspace_libs.code_loader import _load_run_from_source
from workspace_libs.node_sdk import NodeContext

CODE = "def run(ctx):\n    return None\n"
CODE_HASH = hashlib.sha256(CODE.encode()).hexdigest()
SCHEMA = merge_reserved_execution_schema(
    {"type": "object", "properties": {"language": {"type": "string", "default": "zh"}}}
)


@dataclass
class MemoCase:
    repo: ExecutorLeaseRepository
    job_db: JobQueries
    workspace_id: str
    job_id: str
    node: object
    claimed: ClaimedExecution
    effective_config: dict
    input_refs: tuple[tuple[str, str], ...]


def _case(
    job_db: JobQueries,
    tmp_path: Path,
    *,
    code: str = CODE,
    memoize: bool = True,
    inputs: tuple[str, ...] = (),
    outputs: tuple[str, ...] = ("out.json",),
    timeout_seconds: int = 600,
    workspace_id: str | None = None,
    reuse_workspace: bool = False,
    config_overrides: dict | None = None,
    vault_values: dict[str, str] | None = None,
) -> MemoCase:
    suffix = uuid.uuid4().hex[:12]
    workspace_id = workspace_id or f"memo-{suffix}"
    job_id = f"job-{suffix}"
    node_key = "step"
    raw = {
        "key": workspace_id,
        "label": "Memo",
        "nodes": {
            "_start": {"type": "start"},
            node_key: {
                "type": "code",
                "memoize": memoize,
                "inputs": list(inputs),
                "outputs": list(outputs),
            },
        },
        "edges": [{"from": "_start", "to": node_key}],
    }
    definition = workflow_definition_from_mapping(raw)
    snapshot = serialize_definition(definition)
    node = definition.nodes[node_key]
    with job_db.write() as conn:
        if not reuse_workspace:
            conn.execute("insert into workspaces(id, name) values (%s, %s)", (workspace_id, "Memo"))
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id,"
            " workflow_definition_snapshot_json, frozen_config_json)"
            " values (%s, %s, 'test', %s, %s, '{}')",
            (job_id, workspace_id, job_id, snapshot),
        )
        conn.execute(
            "insert into job_nodes(job_id, node_key, status) values (%s, %s, 'pending')",
            (job_id, node_key),
        )
    code_service = NodeCodeService(job_db.dsn_identity)
    code_service.save_draft(workspace_id, workspace_id, node_key, code, "test")
    code_service.publish(workspace_id, workspace_id, node_key)
    effective_config = {
        "language": "zh",
        "timeout_seconds": timeout_seconds,
        "sandbox_network": False,
        **(config_overrides or {}),
    }
    for name, plaintext in (vault_values or {}).items():
        VaultService(job_db, {}).set(workspace_id, name, plaintext)
    audit = freeze_node_memo_audit(
        job_db,
        node=node,
        config_schema=SCHEMA,
        effective_config=effective_config,
        workspace_id=workspace_id,
    )
    repo = ExecutorLeaseRepository(job_db, data_dir=tmp_path)
    claimed = repo.try_claim(
        LeaseClaimRequest(
            executor_id="code",
            global_capacity=10,
            workspace_id=workspace_id,
            job_id=job_id,
            workflow_key=workspace_id,
            node_key=node_key,
            capability="",
            local_node_limit=None,
            lease_ttl_seconds=60,
            log_path=str(tmp_path / "logs" / "node.log"),
            config_snapshot_json=attach_node_memo_audit("{}", audit),
            agent_definition_hash=hashlib.sha256(code.encode()).hexdigest(),
        )
    )
    assert claimed is not None
    input_refs = tuple(
        (name, "sha256:" + hashlib.sha256(f"input:{name}".encode()).hexdigest()) for name in inputs
    )
    return MemoCase(
        repo,
        job_db,
        workspace_id,
        job_id,
        node,
        claimed,
        effective_config,
        input_refs,
    )


def _result(case: MemoCase, status: str = "completed", **changes) -> ExecutionResult:
    values = {
        "status": status,
        "exit_code": 0 if status == "completed" else 1,
        "produced_artifacts": tuple(case.node.outputs) if status == "completed" else (),
        "node_memo_input_refs": case.input_refs,
    }
    values.update(changes)
    return ExecutionResult(**values)


def _authority(case: MemoCase, name: str = "out.json", payload: bytes = b'{"ok":true}\n') -> dict:
    content_hash = hashlib.sha256(payload).hexdigest()
    version = hashlib.sha256(case.job_id.encode() + name.encode() + payload).hexdigest()[:32]
    row = {
        "name": name,
        "storage_key": f"jobs/{case.workspace_id}/{case.job_id}/.v/{version}/{name}",
        "size_bytes": len(payload),
        "content_hash": content_hash,
    }
    with case.job_db.write() as conn:
        conn.execute(
            "insert into job_artifacts(job_id, node_key, name, storage_key, size_bytes,"
            " content_hash) values (%s, %s, %s, %s, %s, %s)",
            (case.job_id, case.node.key, name, row["storage_key"], len(payload), content_hash),
        )
    return row


def _entries(case: MemoCase) -> list[dict]:
    with case.job_db.read() as conn:
        return [
            dict(row)
            for row in conn.execute(
                "select * from node_memo_entries where workspace_id=%s order by created_at, id",
                (case.workspace_id,),
            ).fetchall()
        ]


def _counts(case: MemoCase) -> tuple[int, int]:
    with case.job_db.read() as conn:
        entries = conn.execute(
            "select count(*) as n from node_memo_entries where workspace_id=%s",
            (case.workspace_id,),
        ).fetchone()["n"]
        refs = conn.execute(
            "select count(*) as n from node_memo_object_refs where workspace_id=%s",
            (case.workspace_id,),
        ).fetchone()["n"]
    return int(entries), int(refs)


def _execute(case: MemoCase, tmp_path: Path, code: str) -> bytes:
    job_dir = tmp_path / "jobs" / case.workspace_id / case.job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    runtime = {"node_config": dict(case.effective_config), "capability": case.node.capability}
    context = NodeContext({"id": case.job_id}, job_dir, runtime)
    run = _load_run_from_source(code)
    run.__globals__["runtime"] = runtime
    run(context)
    return (job_dir / "out.json").read_bytes()


def _finish(case: MemoCase, payload: bytes) -> None:
    _authority(case, payload=payload)
    assert case.repo.finish(case.claimed.lease_id, _result(case)) is True


def _fingerprint(case: MemoCase, code: str, workspace_id: str | None = None) -> str:
    document = build_effective_config_document(SCHEMA, case.effective_config, {})
    return build_fingerprint(
        workspace_id=workspace_id or case.workspace_id,
        node_key="step",
        code_hash=hashlib.sha256(code.encode()).hexdigest(),
        input_refs=(),
        effective_config=document,
        declared_inputs=(),
        expected_outputs=("out.json",),
        capability="",
    ).fingerprint_hash
