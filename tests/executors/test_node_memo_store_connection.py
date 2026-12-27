from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from server.app.agent_broker import AgentExecutionBroker, AgentExecutionRequest
from server.app.agent_broker.claim_batch import claim_batch
from server.app.agent_broker.claim_scan import AgentClaim
from server.app.agent_broker.code_manifest_config import (
    resolve_code_manifest_config,
    split_manifest_config,
)
from server.app.agent_control.registry import AgentWorkerRegistry
from server.app.executors.leases import ExecutorLeaseRepository
from server.app.executors.models import ClaimedExecution, LeaseClaimRequest
from server.app.jobs import JobQueries
from server.app.services.connection_adapters import AcquiredToken, ConnectionAdapter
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
from tests.executors.node_memo_store_helpers import (
    MemoCase,
    _counts,
    _entries,
    _execute,
    _finish,
)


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


@pytest.fixture(autouse=True)
def vault_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", Fernet.generate_key().decode())


@pytest.fixture
def sequential_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    issued = iter(("issued-token-1", "issued-token-2"))

    def authenticate(config, secrets):
        return AcquiredToken(token=next(issued), expires_at=None)

    adapter = ConnectionAdapter(
        type="static_bearer",
        description="sequential test tokens",
        required_config_keys=(),
        secret_keys=("token",),
        authenticate=authenticate,
        probe=lambda config, secrets: "ok",
    )
    monkeypatch.setattr(ConnectionService, "_adapter", lambda self, type_name: adapter)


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


def test_local_sequential_acquired_tokens_never_store(
    job_db: JobQueries, tmp_path: Path, sequential_tokens: None
) -> None:
    workspace_id = "memo-token-local"
    _seed_workspace(job_db, workspace_id)
    code = "def run(ctx):\n    return ctx.artifacts.write_text('out.json', ctx.config['connection_config']['token'])\n"
    first = _local_case(job_db, tmp_path, workspace_id, code, "job-local-1")
    first_payload = _execute(first, tmp_path, code)
    second = _local_case(job_db, tmp_path, workspace_id, code, "job-local-2")
    second_payload = _execute(second, tmp_path, code)

    assert first_payload == b"issued-token-1"
    assert second_payload == b"issued-token-2"
    assert _fingerprint(first, code) == _fingerprint(second, code)

    _finish(first, first_payload)
    _finish(second, second_payload)

    assert _counts(first) == (0, 0)
    assert _counts(second) == (0, 0)


def test_remote_single_sequential_acquired_tokens_never_store(
    job_db: JobQueries, tmp_path: Path, sequential_tokens: None
) -> None:
    workspace_id = "memo-token-single"
    _seed_workspace(job_db, workspace_id)
    _register_worker(job_db)
    code = "def run(ctx):\n    return ctx.artifacts.write_text('out.json', ctx.config['connection_config']['token'])\n"
    first_broker, _ = _remote_request(job_db, tmp_path, workspace_id, code, "job-single-1")
    first_claim = first_broker.claim("worker")
    assert first_claim is not None
    first = _remote_case(first_broker, tmp_path, first_claim, code)
    first_payload = _execute(first, tmp_path, code)
    second_broker, _ = _remote_request(job_db, tmp_path, workspace_id, code, "job-single-2")
    second_claim = second_broker.claim("worker")
    assert second_claim is not None
    second = _remote_case(second_broker, tmp_path, second_claim, code)
    second_payload = _execute(second, tmp_path, code)

    assert first_payload == b"issued-token-1"
    assert second_payload == b"issued-token-2"
    assert _fingerprint(first, code) == _fingerprint(second, code)

    _finish(first, first_payload)
    _finish(second, second_payload)

    assert _counts(first) == (0, 0)
    assert _counts(second) == (0, 0)


def test_remote_batch_sequential_acquired_tokens_never_store(
    job_db: JobQueries, tmp_path: Path, sequential_tokens: None
) -> None:
    workspace_id = "memo-token-batch"
    _seed_workspace(job_db, workspace_id)
    _register_worker(job_db)
    code = "def run(ctx):\n    return ctx.artifacts.write_text('out.json', ctx.config['connection_config']['token'])\n"
    broker, _ = _remote_request(job_db, tmp_path, workspace_id, code, "job-batch-1")
    _remote_request(job_db, tmp_path, workspace_id, code, "job-batch-2")
    claims = claim_batch(broker, "worker", None, None, limit=2)
    assert len(claims) == 2
    cases = [_remote_case(broker, tmp_path, claim, code) for claim in claims]
    payloads = [_execute(case, tmp_path, code) for case in cases]

    assert set(payloads) == {b"issued-token-1", b"issued-token-2"}
    assert _fingerprint(cases[0], code) == _fingerprint(cases[1], code)
    for case, payload in zip(cases, payloads, strict=True):
        _finish(case, payload)

    assert _counts(cases[0]) == (0, 0)
    assert _counts(cases[1]) == (0, 0)


@pytest.mark.parametrize(
    "expression",
    [
        "ctx.config['connection_config']['base_url']",
        "ctx.service_config('cms')['base_url']",
    ],
)
def test_public_connection_field_stores_complete_result(
    job_db: JobQueries, tmp_path: Path, expression: str
) -> None:
    workspace_id = "memo-token-public"
    _seed_workspace(job_db, workspace_id)
    code = f"def run(ctx):\n    return ctx.artifacts.write_text('out.json', {expression})\n"
    case = _local_case(job_db, tmp_path, workspace_id, code, "job-public")
    payload = _execute(case, tmp_path, code)
    assert payload == b"https://service.invalid"

    _finish(case, payload)

    assert _counts(case) == (1, 1)
    assert _entries(case)[0]["fingerprint_hash"] == _fingerprint(case, code)


def _assert_snapshot_clean(case: MemoCase) -> None:
    with case.job_db.read() as conn:
        snapshot = conn.execute(
            "select config_snapshot_json from node_runs where id=%s", (case.claimed.node_run_id,)
        ).fetchone()["config_snapshot_json"]
    assert "acquired-token" not in snapshot
    assert "acquired-nonce" not in snapshot
    assert "connection-plaintext" not in snapshot


def _assert_preauth_values(case: MemoCase, payload: bytes) -> None:
    config = case.effective_config["connection_config"]
    assert config["nonce"] == "stored-nonce"
    assert config["client_params"] == {"stored": "value"}
    assert json.loads(payload) == {"nonce": "stored-nonce", "params": {"stored": "value"}}
    _assert_snapshot_clean(case)


@pytest.fixture
def mutating_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def authenticate(config, secrets):
        nonlocal calls
        calls += 1
        config["nonce"] = f"acquired-nonce-{calls}"
        config["client_params"]["token"] = f"acquired-token-{calls}"
        return AcquiredToken(token=f"acquired-token-{calls}", expires_at=None)

    adapter = ConnectionAdapter(
        type="static_bearer",
        description="mutating test adapter",
        required_config_keys=(),
        secret_keys=("token",),
        authenticate=authenticate,
        probe=lambda config, secrets: "ok",
    )
    monkeypatch.setattr(ConnectionService, "_adapter", lambda self, type_name: adapter)


def _mutation_code() -> str:
    return (
        "def run(ctx):\n"
        "    return ctx.artifacts.write_json('out.json', {"
        "'nonce': ctx.config['connection_config']['nonce'], "
        "'params': ctx.config['connection_config']['client_params']})\n"
    )


def test_local_adapter_mutation_cannot_change_public_identity_or_store(
    job_db: JobQueries, tmp_path: Path, mutating_identity: None
) -> None:
    workspace_id = "memo-mutation-local"
    _seed_workspace(job_db, workspace_id)
    code = _mutation_code()
    first = _local_case(job_db, tmp_path, workspace_id, code, "job-mutation-local-1")
    first_payload = _execute(first, tmp_path, code)
    second = _local_case(job_db, tmp_path, workspace_id, code, "job-mutation-local-2")
    second_payload = _execute(second, tmp_path, code)

    _finish(first, first_payload)
    _finish(second, second_payload)

    assert _counts(first) == (0, 0)
    assert _counts(second) == (0, 0)
    _assert_preauth_values(first, first_payload)
    _assert_preauth_values(second, second_payload)
    assert _fingerprint(first, code) == _fingerprint(second, code)


def test_remote_single_adapter_mutation_cannot_change_public_identity_or_store(
    job_db: JobQueries, tmp_path: Path, mutating_identity: None
) -> None:
    workspace_id = "memo-mutation-single"
    _seed_workspace(job_db, workspace_id)
    _register_worker(job_db)
    code = _mutation_code()
    first_broker, _ = _remote_request(job_db, tmp_path, workspace_id, code, "job-mutation-single-1")
    first_claim = first_broker.claim("worker")
    assert first_claim is not None
    first = _remote_case(first_broker, tmp_path, first_claim, code)
    first_payload = _execute(first, tmp_path, code)
    second_broker, _ = _remote_request(
        job_db, tmp_path, workspace_id, code, "job-mutation-single-2"
    )
    second_claim = second_broker.claim("worker")
    assert second_claim is not None
    second = _remote_case(second_broker, tmp_path, second_claim, code)
    second_payload = _execute(second, tmp_path, code)

    _finish(first, first_payload)
    _finish(second, second_payload)

    assert _counts(first) == (0, 0)
    assert _counts(second) == (0, 0)
    _assert_preauth_values(first, first_payload)
    _assert_preauth_values(second, second_payload)
    assert _fingerprint(first, code) == _fingerprint(second, code)


def test_remote_batch_adapter_mutation_cannot_change_public_identity_or_store(
    job_db: JobQueries, tmp_path: Path, mutating_identity: None
) -> None:
    workspace_id = "memo-mutation-batch"
    _seed_workspace(job_db, workspace_id)
    _register_worker(job_db)
    code = _mutation_code()
    broker, _ = _remote_request(job_db, tmp_path, workspace_id, code, "job-mutation-batch-1")
    _remote_request(job_db, tmp_path, workspace_id, code, "job-mutation-batch-2")
    claims = claim_batch(broker, "worker", None, None, limit=2)
    assert len(claims) == 2
    cases = [_remote_case(broker, tmp_path, claim, code) for claim in claims]
    payloads = [_execute(case, tmp_path, code) for case in cases]

    for case, payload in zip(cases, payloads, strict=True):
        _finish(case, payload)

    assert _counts(cases[0]) == (0, 0)
    assert _counts(cases[1]) == (0, 0)
    for case, payload in zip(cases, payloads, strict=True):
        _assert_preauth_values(case, payload)
    assert _fingerprint(cases[0], code) == _fingerprint(cases[1], code)


def test_static_bearer_key_order_is_canonical_but_direct_map_observation_unsupported(
    job_db: JobQueries, tmp_path: Path
) -> None:
    workspace_id = "memo-key-order"
    _seed_workspace(job_db, workspace_id)
    connections = ConnectionService(job_db, {})
    connections.update("cms", config={"client_params": {"a": 1, "b": 2}})
    code = (
        "import json\n"
        "def run(ctx):\n"
        "    return ctx.artifacts.write_text('out.json', "
        "json.dumps(ctx.config['connection_config']['client_params']))\n"
    )
    first = _local_case(job_db, tmp_path, workspace_id, code, "job-key-order-1")
    first_payload = _execute(first, tmp_path, code)
    connections.update("cms", config={"client_params": {"b": 2, "a": 1}})
    second = _local_case(job_db, tmp_path, workspace_id, code, "job-key-order-2")
    second_payload = _execute(second, tmp_path, code)

    assert first_payload == second_payload == b'{"a": 1, "b": 2}'
    assert _fingerprint(first, code) == _fingerprint(second, code)

    _finish(first, first_payload)
    _finish(second, second_payload)

    assert _counts(first) == (0, 0)
    assert _counts(second) == (0, 0)


def _composite_base_url() -> dict:
    return {"z": [2, {"b": False, "a": None}], "a": {"nested": "value"}}


def _composite_expression(expression: str) -> str:
    return f"def run(ctx):\n    return ctx.artifacts.write_json('out.json', {expression})\n"


def _assert_non_scalar_audit(case: MemoCase) -> None:
    with case.job_db.read() as conn:
        snapshot = conn.execute(
            "select config_snapshot_json from node_runs where id=%s", (case.claimed.node_run_id,)
        ).fetchone()["config_snapshot_json"]
    supported, reason, _ = frozen_node_memo_config(snapshot)
    assert not supported and reason == "non_scalar_public_config"


@pytest.mark.parametrize(
    "expression",
    [
        "ctx.config['connection_config']['base_url']",
        "runtime['node_config']['connection_config']['base_url']",
        "ctx.service_config('cms')['base_url']",
    ],
)
def test_local_composite_base_url_never_stores(
    job_db: JobQueries, tmp_path: Path, expression: str
) -> None:
    workspace_id = "memo-composite-local"
    _seed_workspace(job_db, workspace_id)
    ConnectionService(job_db, {}).update("cms", config={"base_url": _composite_base_url()})
    code = _composite_expression(expression)
    case = _local_case(job_db, tmp_path, workspace_id, code, "job-composite-local")
    payload = _execute(case, tmp_path, code)

    assert json.loads(payload) == _composite_base_url()

    _finish(case, payload)

    assert _counts(case) == (0, 0)
    _assert_non_scalar_audit(case)


@pytest.mark.parametrize(
    "expression",
    [
        "ctx.config['connection_config']['base_url']",
        "runtime['node_config']['connection_config']['base_url']",
        "ctx.service_config('cms')['base_url']",
    ],
)
def test_remote_single_composite_base_url_never_stores(
    job_db: JobQueries, tmp_path: Path, expression: str
) -> None:
    workspace_id = "memo-composite-single"
    _seed_workspace(job_db, workspace_id)
    _register_worker(job_db)
    ConnectionService(job_db, {}).update("cms", config={"base_url": _composite_base_url()})
    code = _composite_expression(expression)
    broker, _ = _remote_request(job_db, tmp_path, workspace_id, code, "job-composite-single")
    claim = broker.claim("worker")
    assert claim is not None
    case = _remote_case(broker, tmp_path, claim, code)
    payload = _execute(case, tmp_path, code)

    assert json.loads(payload) == _composite_base_url()

    _finish(case, payload)

    assert _counts(case) == (0, 0)
    _assert_non_scalar_audit(case)


def test_remote_batch_composite_base_url_never_stores(job_db: JobQueries, tmp_path: Path) -> None:
    workspace_id = "memo-composite-batch"
    _seed_workspace(job_db, workspace_id)
    _register_worker(job_db)
    ConnectionService(job_db, {}).update("cms", config={"base_url": _composite_base_url()})
    expressions = (
        "ctx.config['connection_config']['base_url']",
        "runtime['node_config']['connection_config']['base_url']",
        "ctx.service_config('cms')['base_url']",
    )
    broker, _ = _remote_request(
        job_db,
        tmp_path,
        workspace_id,
        _composite_expression(expressions[0]),
        "job-composite-batch-ctx",
    )
    _remote_request(
        job_db,
        tmp_path,
        workspace_id,
        _composite_expression(expressions[1]),
        "job-composite-batch-runtime",
    )
    _remote_request(
        job_db,
        tmp_path,
        workspace_id,
        _composite_expression(expressions[2]),
        "job-composite-batch-service",
    )
    claims = claim_batch(broker, "worker", None, None, limit=3)
    assert len(claims) == 3
    job_ids = (
        "job-composite-batch-ctx",
        "job-composite-batch-runtime",
        "job-composite-batch-service",
    )
    codes = dict(zip(job_ids, expressions, strict=True))
    cases = {
        claim.job_id: _remote_case(broker, tmp_path, claim, codes[claim.job_id]) for claim in claims
    }

    for expression, job_id in zip(expressions, job_ids, strict=True):
        code = _composite_expression(expression)
        case = cases[job_id]
        payload = _execute(case, tmp_path, code)
        assert json.loads(payload) == _composite_base_url()
        _finish(case, payload)

    assert _counts(cases[job_ids[0]]) == (0, 0)
    assert _counts(cases[job_ids[1]]) == (0, 0)
    assert _counts(cases[job_ids[2]]) == (0, 0)
    for job_id in job_ids:
        _assert_non_scalar_audit(cases[job_id])


def test_composite_base_url_finish_rejects_stale_supported_audit(
    job_db: JobQueries, tmp_path: Path
) -> None:
    workspace_id = "memo-composite-stale-audit"
    _seed_workspace(job_db, workspace_id)
    ConnectionService(job_db, {}).update("cms", config={"base_url": _composite_base_url()})
    code = _composite_expression("ctx.config['connection_config']['base_url']")
    case = _local_case(job_db, tmp_path, workspace_id, code, "job-composite-stale")
    payload = _execute(case, tmp_path, code)
    with case.job_db.read() as conn:
        snapshot = conn.execute(
            "select config_snapshot_json from node_runs where id=%s", (case.claimed.node_run_id,)
        ).fetchone()["config_snapshot_json"]
    _, _, document = frozen_node_memo_config(snapshot)
    from server.app.services.node_memo import attach_node_memo_audit

    stale = attach_node_memo_audit(
        "{}",
        {
            "version": 1,
            "supported": True,
            "reason": "",
            "effective_config": document,
        },
    )
    with case.job_db.write() as conn:
        conn.execute(
            "update node_runs set config_snapshot_json=%s where id=%s",
            (stale, case.claimed.node_run_id),
        )

    assert frozen_node_memo_config(stale)[0] is True
    _finish(case, payload)

    assert _counts(case) == (0, 0)
