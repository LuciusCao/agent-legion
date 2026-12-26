"""Batch claim route tests (issue #546; #547 retired the single-object path).

``POST /api/agent-executions/claim`` promotes up to ``limit`` executions in
one transaction and answers ``{"claims": [...]}`` (empty batch = 204). Since
#547 EVERY request takes the batch path — the default ``limit=1`` answers a
one-element ``claims`` list; the pre-#546 byte-identical single-object body
is gone (batch claim shipped in 0.7.4, the mixed-fleet window closed).
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server.app.executors.models import ExecutionResult
from server.app.storage.host_metrics import HostStorageSample, write_host_sample
from shared.protocol import PROTOCOL_VERSION
from tests.executors.leases.helpers import (
    _claim_request,
    _create_job_in_workspace,
    _setup_workspace,
)
from tests.helpers.agent_worker_api import (
    authenticate_admin,
    empty_archive,
    enqueue_code,
    insert_code_job_rows,
    make_app,
    register,
    seed_request,
)

_CLAIM_URL = "/api/agent-executions/claim"

_SINGLE_CLAIM_KEYS = {
    "execution_id",
    "lease_id",
    "workspace_id",
    "job_id",
    "node_key",
    "agent_id",
    "kind",
    "execution_generation",
    "lease_ttl_seconds",
    "manifest",
    "bundle_url",
}


def _batch_claim(client: TestClient, token: str, payload: dict) -> object:
    response = client.post(
        _CLAIM_URL,
        headers={"X-Agent-Worker-Token": token},
        json={"worker_id": "home-mini", **payload},
    )
    return response


def test_batch_claim_returns_claims_list(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    for index in range(3):
        seed_request(app.state.job_db, job_id=f"job-{index}", limit=10)

    with TestClient(app) as client:
        authenticate_admin(client)
        token = register(client)["worker_token"]
        response = _batch_claim(client, token, {"limit": 3})

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"claims"}
    claims = body["claims"]
    assert len(claims) == 3
    assert {claim["job_id"] for claim in claims} == {"job-0", "job-1", "job-2"}
    assert all(set(claim) == _SINGLE_CLAIM_KEYS for claim in claims)
    assert len({claim["lease_id"] for claim in claims}) == 3


def test_default_limit_answers_one_element_claims_list(tmp_path: Path) -> None:
    """#547 回归：不发 limit（或 limit=1）也走批路径——单元素 claims 列表，
    单对象响应形态已退役。"""
    app = make_app(tmp_path)
    seed_request(app.state.job_db, job_id="job-1", limit=2)
    seed_request(app.state.job_db, job_id="job-2", limit=2)

    with TestClient(app) as client:
        authenticate_admin(client)
        token = register(client)["worker_token"]
        for payload in ({"worker_id": "home-mini"}, {"worker_id": "home-mini", "limit": 1}):
            response = client.post(
                _CLAIM_URL,
                headers={"X-Agent-Worker-Token": token},
                json=payload,
            )
            assert response.status_code == 200, response.text
            body = response.json()
            assert set(body) == {"claims"}
            assert len(body["claims"]) == 1
            assert set(body["claims"][0]) == _SINGLE_CLAIM_KEYS


def test_batch_claim_empty_queue_is_204(tmp_path: Path) -> None:
    app = make_app(tmp_path)

    with TestClient(app) as client:
        authenticate_admin(client)
        token = register(client)["worker_token"]
        response = _batch_claim(client, token, {"limit": 8})

    assert response.status_code == 204


def test_batch_claim_respects_per_pool_limits(tmp_path: Path) -> None:
    """分池批申请过路由层：agent_limit=1 + code_limit=1 → 一批恰 1+1。"""
    app = make_app(tmp_path)
    seed_request(app.state.job_db, job_id="job-agent", limit=10)
    insert_code_job_rows(app.state.job_db, job_id="job-code")
    enqueue_code(app.state.agent_broker, job_id="job-code")

    with TestClient(app) as client:
        authenticate_admin(client)
        token = register(
            client,
            protocol_version=PROTOCOL_VERSION,
            max_code_concurrency=4,
            # v3+ 的 model 声明必须带 runtime（注册校验）。
            models=[{"provider": "gateway", "model": "test-model", "runtime": "pi"}],
        )["worker_token"]
        response = _batch_claim(client, token, {"limit": 8, "agent_limit": 1, "code_limit": 1})

    assert response.status_code == 200, response.text
    claims = response.json()["claims"]
    assert sorted(claim["kind"] for claim in claims) == ["agent", "code"]
    assert {claim["job_id"] for claim in claims} == {"job-agent", "job-code"}


def test_batch_claim_rejects_invalid_limit(tmp_path: Path) -> None:
    app = make_app(tmp_path)

    with TestClient(app) as client:
        authenticate_admin(client)
        token = register(client)["worker_token"]
        response = _batch_claim(client, token, {"limit": 0})

    assert response.status_code == 422


def test_batch_claim_rejects_invalid_node_concurrency_limits(tmp_path: Path) -> None:
    """#1158：节点级并发上限的 Host 侧契约校验——值须为 1..2048 的整数、
    key 非空；合法映射（含空 map = 清空）照常进入 claim 流程。bool/数字串
    的宽松强转与既有 max_concurrency 等字段的契约行为一致（lax 模式）。"""
    app = make_app(tmp_path)

    with TestClient(app) as client:
        authenticate_admin(client)
        token = register(client)["worker_token"]
        for bad in (0, -1, 2049, 1.5):
            response = _batch_claim(client, token, {"node_concurrency_limits": {"heavy": bad}})
            assert response.status_code == 422, (bad, response.text)
        response = _batch_claim(client, token, {"node_concurrency_limits": {"": 1}})
        assert response.status_code == 422, response.text
        # 合法映射与显式空 map 都是 204（空队列），不是 422。
        for good in ({"heavy": 1}, {}):
            response = _batch_claim(client, token, {"node_concurrency_limits": good})
            assert response.status_code == 204, (good, response.text)


def test_pool_limits_alone_cap_per_pool(tmp_path: Path) -> None:
    """分池上限在 limit=1 的稳态补位形态（预算和=1）仍然生效——
    agent_limit=0 的池完全不受供给（#547 起全部请求共用本批路径）。"""
    app = make_app(tmp_path)
    seed_request(app.state.job_db, job_id="job-1", limit=10)

    with TestClient(app) as client:
        authenticate_admin(client)
        token = register(client)["worker_token"]
        response = _batch_claim(client, token, {"limit": 1, "agent_limit": 1, "code_limit": 0})

    assert response.status_code == 200, response.text
    assert set(response.json()) == {"claims"}
    assert len(response.json()["claims"]) == 1


def test_batch_response_drops_only_the_broken_item() -> None:
    """批内单条注入失败（如 code manifest 解析异常）只剔该条——其余兄弟
    照常交付；全丢才回落 204。纯单元：无需 app/DB。"""
    from types import SimpleNamespace

    from server.app.agent_broker.claim_scan import AgentClaim
    from server.app.routes import agent_worker_claim_response as response_module

    def _claim(execution_id: str) -> AgentClaim:
        return AgentClaim(
            execution_id=execution_id,
            workspace_id="ws",
            job_id=f"job-{execution_id}",
            node_key="n",
            agent_id="a",
            lease_id=f"lease-{execution_id}",
            node_run_id=1,
            manifest={},
        )

    # #755 codex P1：claim 下发 max_archive_bytes 从 settings 读——纯单元
    # 路径给最小 settings 桩（生产为真实 Settings）。
    settings = SimpleNamespace(
        executor_runtime=SimpleNamespace(
            agent_workers=SimpleNamespace(max_archive_bytes=64 * 1024 * 1024)
        )
    )
    original = response_module.build_claim_response

    def flaky(broker, settings, job_artifact_objects, worker, claimed):  # type: ignore[no-untyped-def]
        if claimed.execution_id == "bad":
            raise RuntimeError("manifest resolution exploded")
        return original(broker, settings, job_artifact_objects, worker, claimed)

    response_module.build_claim_response = flaky
    try:
        broker = SimpleNamespace(lease_ttl_seconds=90)
        result = response_module.build_batch_claim_response(
            broker, settings, None, {"protocol_version": 5}, [_claim("good"), _claim("bad")]
        )
        assert hasattr(result, "claims"), "partial batch must stay a 200 payload"
        assert [item.execution_id for item in result.claims] == ["good"]

        all_dropped = response_module.build_batch_claim_response(
            broker, settings, None, {"protocol_version": 5}, [_claim("bad")]
        )
    finally:
        response_module.build_claim_response = original
    assert all_dropped.status_code == 204, "all items dropped = the empty-batch 204"


def test_claim_response_injects_max_archive_bytes(tmp_path: Path) -> None:
    """#755 codex P1：两种 kind 的 claim manifest 都注入 Host 实例设置的
    max_archive_bytes 实际值（Worker 换轨预检的判定口径；claim 响应路径
    内存态注入，不持久化）。"""
    app = make_app(tmp_path)
    seed_request(app.state.job_db, job_id="job-agent", limit=10)
    insert_code_job_rows(app.state.job_db, job_id="job-code")
    enqueue_code(app.state.agent_broker, job_id="job-code")
    expected = app.state.settings.executor_runtime.agent_workers.max_archive_bytes

    with TestClient(app) as client:
        authenticate_admin(client)
        token = register(
            client,
            protocol_version=PROTOCOL_VERSION,
            max_code_concurrency=4,
            models=[{"provider": "gateway", "model": "test-model", "runtime": "pi"}],
        )["worker_token"]
        response = _batch_claim(client, token, {"limit": 8})

    assert response.status_code == 200, response.text
    claims = response.json()["claims"]
    assert sorted(claim["kind"] for claim in claims) == ["agent", "code"]
    assert all(claim["manifest"]["max_archive_bytes"] == expected for claim in claims)


def test_claim_response_carries_execution_generation(tmp_path: Path) -> None:
    """EXEC-GENERATION-001：claim 响应携带请求行的代次戳（观测字段）。"""
    app = make_app(tmp_path)
    seed_request(app.state.job_db, job_id="job-gen", limit=2)

    with TestClient(app) as client:
        authenticate_admin(client)
        token = register(client)["worker_token"]
        response = _batch_claim(client, token, {"limit": 1})

    assert response.status_code == 200, response.text
    claim = response.json()["claims"][0]
    assert claim["execution_generation"] == 0
    assert claim["manifest"]["job_id"] == "job-gen"


def test_claim_response_carries_actual_host_lease_ttl(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    app.state.agent_broker.lease_ttl_seconds = 42
    seed_request(app.state.job_db, job_id="job-ttl", limit=2)

    with TestClient(app) as client:
        authenticate_admin(client)
        token = register(client)["worker_token"]
        response = _batch_claim(client, token, {"limit": 1})

    assert response.status_code == 200, response.text
    assert response.json()["claims"][0]["lease_ttl_seconds"] == 42


def _host_sample(tmp_path: Path, available: int) -> None:
    write_host_sample(
        tmp_path / "host-metrics" / "sample.json",
        HostStorageSample(
            "docker_desktop",
            True,
            datetime.now(UTC),
            available,
            2048,
            4096,
        ),
    )


def _storage_env(monkeypatch) -> None:
    monkeypatch.setenv("AGENT_LEGION_S3_BUCKET", "bucket")
    monkeypatch.setenv("AGENT_LEGION_S3_ENDPOINT", "http://seaweedfs:8333")
    monkeypatch.setenv("AGENT_LEGION_STORAGE_WARNING_AVAILABLE_BYTES", "100")
    monkeypatch.setenv("AGENT_LEGION_STORAGE_HARD_AVAILABLE_BYTES", "50")
    monkeypatch.setenv("AGENT_LEGION_STORAGE_RESUME_AVAILABLE_BYTES", "150")


def test_low_host_pauses_only_new_remote_claims(tmp_path: Path, monkeypatch) -> None:
    _storage_env(monkeypatch)
    _host_sample(tmp_path, 500)
    app = make_app(tmp_path)
    seed_request(app.state.job_db, job_id="job-storage-1", limit=10)
    seed_request(app.state.job_db, job_id="job-storage-2", limit=10)

    with TestClient(app) as client:
        token = register(client)["worker_token"]
        first = _batch_claim(client, token, {"limit": 1})
        assert first.status_code == 200, first.text
        claimed = first.json()["claims"][0]

        _host_sample(tmp_path, 50)
        blocked = _batch_claim(client, token, {"limit": 1})
        assert blocked.status_code == 503, blocked.text
        assert blocked.json() == {"detail": "storage_backpressure"}
        assert int(blocked.headers["Retry-After"]) > 0

        heartbeat = client.post(
            f"/api/agent-executions/{claimed['execution_id']}/heartbeat",
            headers={"X-Agent-Worker-Token": token, "X-Agent-Lease-Id": claimed["lease_id"]},
        )
        assert heartbeat.status_code == 204, heartbeat.text
        report = client.post(
            f"/api/agent-executions/{claimed['execution_id']}/result",
            headers={
                "X-Agent-Worker-Token": token,
                "X-Agent-Lease-Id": claimed["lease_id"],
                "X-Agent-Result": json.dumps({"status": "failed", "exit_code": 1}),
            },
            content=empty_archive(),
        )
        assert report.status_code == 204, report.text

        _host_sample(tmp_path, 149)
        assert _batch_claim(client, token, {"limit": 1}).status_code == 503
        _host_sample(tmp_path, 150)
        resumed = _batch_claim(client, token, {"limit": 1})
        assert resumed.status_code == 200, resumed.text


def test_low_host_pauses_local_code_claims_but_not_heartbeat_or_finish(
    tmp_path: Path, monkeypatch
) -> None:
    _storage_env(monkeypatch)
    _host_sample(tmp_path, 500)
    app = make_app(tmp_path)
    workspace_id, job_id = _setup_workspace(
        app.state.job_db, "storage-backpressure-local", local_limit=None
    )
    other_job = _create_job_in_workspace(app.state.job_db, workspace_id)
    first_request = _claim_request(workspace_id, job_id, local_node_limit=None)
    other_request = _claim_request(workspace_id, other_job, local_node_limit=None)
    lease = app.state.executor_leases.try_claim(first_request)
    assert lease is not None

    _host_sample(tmp_path, 50)
    assert app.state.executor_leases.heartbeat(lease.lease_id, 60) is True
    assert app.state.executor_leases.try_claim(other_request) is None
    assert app.state.executor_leases.try_claim_many([other_request]) == [None]
    assert app.state.executor_leases.finish(
        lease.lease_id, ExecutionResult(status="completed", exit_code=0)
    )

    _host_sample(tmp_path, 149)
    assert app.state.executor_leases.try_claim(other_request) is None
    _host_sample(tmp_path, 150)
    assert app.state.executor_leases.try_claim(other_request) is not None


@pytest.mark.parametrize("first_read", ["claim", "ops"])
def test_ops_and_claim_share_hysteresis(tmp_path: Path, monkeypatch, first_read: str) -> None:
    _storage_env(monkeypatch)
    monkeypatch.setattr(
        "server.app.services.ops_metrics.storage.collect_seaweedfs_volumes",
        lambda *args, **kwargs: [],
    )
    app = make_app(tmp_path)
    seed_request(app.state.job_db, job_id="job-ops-hysteresis", limit=10)

    with TestClient(app) as client:
        token = register(client)["worker_token"]
        if first_read == "claim":
            _host_sample(tmp_path, 50)
            assert _batch_claim(client, token, {"limit": 1}).status_code == 503
            _host_sample(tmp_path, 120)
            ops = client.get("/api/ops/storage")
            assert ops.status_code == 200, ops.text
            assert ops.json()["storage_guard_state"] == "hard"
            assert _batch_claim(client, token, {"limit": 1}).status_code == 503
        else:
            _host_sample(tmp_path, 50)
            ops = client.get("/api/ops/storage")
            assert ops.status_code == 200, ops.text
            assert ops.json()["storage_guard_state"] == "hard"
            _host_sample(tmp_path, 120)
            assert _batch_claim(client, token, {"limit": 1}).status_code == 503
            assert client.get("/api/ops/storage").json()["storage_guard_state"] == "hard"

        _host_sample(tmp_path, 150)
        resumed = _batch_claim(client, token, {"limit": 1})
        assert resumed.status_code == 200, resumed.text
        recovered = client.get("/api/ops/storage")
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["storage_guard_state"] == "normal"


def test_delayed_ops_cannot_overwrite_newer_hard_sample(tmp_path: Path, monkeypatch) -> None:
    _storage_env(monkeypatch)
    monkeypatch.setattr(
        "server.app.services.ops_metrics.storage.collect_seaweedfs_volumes",
        lambda *args, **kwargs: [],
    )
    from server.app.storage import storage_backpressure as backpressure

    read_started = threading.Event()
    release_read = threading.Event()
    release_old_evaluate = threading.Event()
    original_read = backpressure.read_host_storage
    original_evaluate = backpressure.HostStorageBackpressure.evaluate

    def controlled_read(config, *, local_storage, now):
        reading = original_read(config, local_storage=local_storage, now=now)
        available = (
            reading.sample.host_filesystem_available_bytes if reading.sample is not None else None
        )
        if available == 150:
            read_started.set()
            assert release_read.wait(timeout=10)
        return reading

    def controlled_evaluate(self, host=None):
        available = (
            host.sample.host_filesystem_available_bytes
            if host is not None and host.sample is not None
            else None
        )
        if available == 150:
            assert release_old_evaluate.wait(timeout=10)
        return original_evaluate(self) if host is None else original_evaluate(self, host)

    monkeypatch.setattr(backpressure, "read_host_storage", controlled_read)
    monkeypatch.setattr(
        "server.app.services.ops_metrics.storage.read_host_storage",
        controlled_read,
        raising=False,
    )
    monkeypatch.setattr(backpressure.HostStorageBackpressure, "evaluate", controlled_evaluate)
    app = make_app(tmp_path)
    seed_request(app.state.job_db, job_id="job-ops-race", limit=10)

    with TestClient(app) as client:
        token = register(client)["worker_token"]
        _host_sample(tmp_path, 150)
        with ThreadPoolExecutor(max_workers=2) as pool:
            get_future = pool.submit(client.get, "/api/ops/storage")
            assert read_started.wait(timeout=10)
            _host_sample(tmp_path, 50)
            first_claim = pool.submit(_batch_claim, client, token, {"limit": 1})
            release_read.set()
            assert first_claim.result(timeout=10).status_code == 503
            release_old_evaluate.set()
            ops = get_future.result(timeout=10)
            assert ops.status_code == 200, ops.text
            assert ops.json()["storage_guard_state"] == "normal"

        _host_sample(tmp_path, 120)
        current = _batch_claim(client, token, {"limit": 1})
        assert current.status_code == 503, current.text
