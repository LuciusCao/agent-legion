"""Host client protocol tests for the Agent Worker (worker.host.client /
heartbeat_ops / registration, #352 rebase split).

claim/heartbeat（单条 + #352 批量）/report 的 Host 协议面与注册重试从
tests/workers/test_agent_worker.py 拆出（rebase 到 0.7.0 后该文件超过
tests 1000 行预算；拆分遵循 0.7.0 已有的 test_agent_worker_service.py
先例——按测试对象分文件，不改任何断言语义）。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
import requests

from shared.protocol import PROTOCOL_VERSION
from worker import executor as agent_worker
from worker.host.errors import HostResponseError, StorageBackpressureError
from worker.registration.retry import register_with_retry


def test_client_claim_raises_auth_error_on_409() -> None:
    client = agent_worker.Client("http://unused")
    client.request = lambda *a, **k: (409, b"unknown or revoked Agent Worker")  # type: ignore[method-assign]
    with pytest.raises(agent_worker.WorkerAuthError):
        client.claim_batch("w1", limit=1, agent_limit=1, code_limit=1)


def test_client_heartbeat_returns_status() -> None:
    client = agent_worker.Client("http://unused")
    client.request = lambda *a, **k: (409, b"")  # type: ignore[method-assign]
    assert client.heartbeat("exec-1", "lease-1") == (409, [])


def test_client_heartbeat_parses_protocol_v2_cancel_body() -> None:
    # 批次 2：v2 Host 的 heartbeat 应答 200 + 取消列表；v1 的 204 无 body。
    client = agent_worker.Client("http://unused")
    client.request = lambda *a, **k: (  # type: ignore[method-assign]
        200,
        b'{"cancelled_execution_ids": ["exec-9", "exec-10"]}',
    )
    assert client.heartbeat("exec-1", "lease-1") == (200, ["exec-9", "exec-10"])
    client.request = lambda *a, **k: (204, b"")  # type: ignore[method-assign]
    assert client.heartbeat("exec-1", "lease-1") == (204, [])


def test_client_claim_declares_live_capacity() -> None:
    client = agent_worker.Client("http://unused")
    seen: list[dict] = []
    client.request = lambda *a, **k: (seen.append(json.loads(k["data"])), (204, b""))[1]  # type: ignore[method-assign]

    assert client.claim_batch("w1", 70, limit=1, agent_limit=1, code_limit=1) == []

    assert seen == [
        {
            "worker_id": "w1",
            "limit": 1,
            "agent_limit": 1,
            "code_limit": 1,
            "max_concurrency": 70,
        }
    ]


def test_client_claim_declares_code_capacity() -> None:
    # 批次 2：每次 poll 重声明 code 池容量（Host 记录并强制）。
    client = agent_worker.Client("http://unused")
    seen: list[dict] = []
    client.request = lambda *a, **k: (seen.append(json.loads(k["data"])), (204, b""))[1]  # type: ignore[method-assign]

    assert client.claim_batch("w1", 70, 4, limit=1, agent_limit=1, code_limit=1) == []

    assert seen == [
        {
            "worker_id": "w1",
            "limit": 1,
            "agent_limit": 1,
            "code_limit": 1,
            "max_concurrency": 70,
            "max_code_concurrency": 4,
        }
    ]


def test_client_claim_declares_node_concurrency_limits() -> None:
    # #1158：节点级并发上限与容量同渠道每次 claim 重声明；显式空 map 也携带
    # （「清空库存值」的唯一通道），None 不携带（Host 保留库存值）。
    client = agent_worker.Client("http://unused")
    seen: list[dict] = []
    client.request = lambda *a, **k: (seen.append(json.loads(k["data"])), (204, b""))[1]  # type: ignore[method-assign]

    client.claim_batch(
        "w1", limit=1, agent_limit=1, code_limit=1, node_concurrency_limits={"heavy": 1}
    )
    client.claim_batch("w1", limit=1, agent_limit=1, code_limit=1, node_concurrency_limits={})
    client.claim_batch("w1", limit=1, agent_limit=1, code_limit=1)

    assert seen[0]["node_concurrency_limits"] == {"heavy": 1}
    assert seen[1]["node_concurrency_limits"] == {}
    assert "node_concurrency_limits" not in seen[2]


def test_client_registration_declares_latest_protocol_and_code_capacity() -> None:
    client = agent_worker.Client("http://unused")
    seen: list[dict] = []
    headers: dict[str, str] = {}

    def stub(*args, **kwargs):  # type: ignore[no-untyped-def]
        seen.append(json.loads(kwargs["data"]))
        headers.update(kwargs["headers"])
        return (
            201,
            f'{{"worker_token": "tok", "host_protocol_version": {PROTOCOL_VERSION},'
            ' "allowed_workspaces": []}'.encode(),
        )

    client.request = stub  # type: ignore[method-assign]

    client.register(
        {
            "worker_id": "w1",
            "runtimes": ["velites"],
            "max_concurrency": 1,
            "max_code_concurrency": 3,
            # #381 版本握手：prepare_runtime_models 产出的映射必须原样进
            # payload（informational 字段无守卫，改名/漏传会静默降级为 {}，
            # 此断言钉住接线——subagent 二轮评审 P3-1）。
            "runtime_versions": {"velites": "velites 0.4.0-alpha"},
        },
        ["token-a", "token-b"],
    )

    assert seen[0]["protocol_version"] == PROTOCOL_VERSION
    assert seen[0]["max_code_concurrency"] == 3
    assert seen[0]["runtime_versions"] == {"velites": "velites 0.4.0-alpha"}
    # issue #35：全部 scoped token 逗号拼进同一个注册请求。
    assert headers["X-Agent-Worker-Register-Tokens"] == "token-a,token-b"


def test_client_registration_fails_closed_against_v3_host() -> None:
    """#338：v4 worker 对只懂 v3 的旧 Host 拒绝注册（升级顺序：先 Host 后 Worker）。"""
    client = agent_worker.Client("http://unused")
    client.request = lambda *a, **k: (  # type: ignore[method-assign]
        201,
        b'{"worker_token": "tok", "host_protocol_version": 3, "allowed_workspaces": []}',
    )

    with pytest.raises(agent_worker.WorkerAuthError, match="upgrade Host before Worker"):
        client.register(
            {"worker_id": "w1", "runtimes": ["pi"], "max_concurrency": 1},
            ["token-a"],
        )


def test_client_registration_rejects_empty_token_list() -> None:
    client = agent_worker.Client("http://unused")
    with pytest.raises(agent_worker.WorkerAuthError, match="no register token"):
        client.register({"worker_id": "w1", "runtimes": ["pi"], "max_concurrency": 1}, [])


def test_client_registration_rejects_old_host_before_claiming() -> None:
    client = agent_worker.Client("http://unused")
    client.request = lambda *a, **k: (  # type: ignore[method-assign]
        201,
        b'{"worker_token": "old-host-token", "allowed_workspaces": []}',
    )

    with pytest.raises(agent_worker.WorkerAuthError, match="upgrade Host before Worker"):
        client.register(
            {"worker_id": "w1", "runtimes": ["pi", "velites"], "max_concurrency": 1},
            ["management-token"],
        )

    assert client.token == ""


def test_client_registration_rejects_permanent_http_errors() -> None:
    client = agent_worker.Client("http://unused")
    client.request = lambda *a, **k: (401, b"bad token")  # type: ignore[method-assign]
    with pytest.raises(agent_worker.WorkerAuthError, match="registration rejected"):
        client.register(
            {"worker_id": "w1", "runtimes": ["pi"], "max_concurrency": 1},
            ["bad-token"],
        )


def test_registration_retries_transient_host_errors_without_traceback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = agent_worker.Client("http://unused")
    calls = 0

    def flaky_register(config: dict, token: str) -> dict:
        nonlocal calls
        del config, token
        calls += 1
        if calls < 3:
            # The transport-level failure register_with_retry treats as
            # "Host temporarily unavailable" (requests raises RequestException
            # subclasses; arbitrary exceptions are NOT retried anymore).
            raise requests.ConnectionError("host unavailable")
        return {"worker_token": "worker-token", "workspaces": []}

    client.register = flaky_register  # type: ignore[method-assign]
    assert register_with_retry(client, {}, ["token"], threading.Event(), 0.001)
    output = capsys.readouterr().out
    assert calls == 3
    assert "retrying" in output
    assert "Traceback" not in output


def test_registration_retries_transient_http_status_errors(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """5xx/429 answers surface as TransientHostError and stay in the retry loop."""
    client = agent_worker.Client("http://unused")
    statuses = [503, 429, 201]

    def flaky_request(*args: object, **kwargs: object) -> tuple[int, bytes]:
        del args, kwargs
        status = statuses.pop(0)
        if status == 201:
            return (
                status,
                f'{{"worker_token": "tok", "host_protocol_version": {PROTOCOL_VERSION}}}'.encode(),
            )
        return (status, b"temporarily unavailable")

    client.request = flaky_request  # type: ignore[method-assign]
    config = {"worker_id": "w1", "runtimes": ["pi"], "max_concurrency": 1}
    assert register_with_retry(client, config, ["token"], threading.Event(), 0.001)
    output = capsys.readouterr().out
    assert "retrying" in output
    assert "HTTP 503" in output


def test_registration_unexpected_client_error_crashes_loudly() -> None:
    """A non-retriable unexpected status (e.g. 404) must not enter the loop."""
    client = agent_worker.Client("http://unused")
    client.request = lambda *a, **k: (404, b"not found")  # type: ignore[method-assign]
    config = {"worker_id": "w1", "runtimes": ["pi"], "max_concurrency": 1}
    with pytest.raises(RuntimeError, match="HTTP 404"):
        register_with_retry(client, config, ["token"], threading.Event(), 0.001)


def test_client_heartbeat_and_report_send_lease_header() -> None:
    """lease 头两车道同在；#843 PR-2 起 report 额外带 v2 format 头（常量
    单一事实来源），且不再发送 X-Agent-Result 头。"""
    from shared.code_contract import (
        RESULT_METADATA_FORMAT_HEADER,
        RESULT_METADATA_FORMAT_V2,
    )

    client = agent_worker.Client("http://unused")
    seen: list[dict] = []
    client.request = lambda *a, **k: (seen.append(k.get("headers") or {}), (204, b""))[1]  # type: ignore[method-assign]
    client.heartbeat("exec-1", "lease-9")
    archive = Path(__file__)
    client.report("exec-1", "lease-9", archive)
    assert [call.get("X-Agent-Lease-Id") for call in seen] == ["lease-9", "lease-9"]
    assert seen[1].get(RESULT_METADATA_FORMAT_HEADER) == RESULT_METADATA_FORMAT_V2
    assert "X-Agent-Result" not in seen[1]


# --- #352: 批量心跳 client 面 -------------------------------------------------


def test_client_heartbeat_batch_posts_executions_and_parses_body() -> None:
    client = agent_worker.Client("http://unused")
    seen: list[dict] = []
    client.request = lambda *a, **k: (  # type: ignore[method-assign]
        seen.append({"method": a[0], "path": a[1], "data": json.loads(k["data"])}),
        (
            200,
            b'{"renewed": ["exec-1"], "lost": ["exec-2"], "cancelled_execution_ids": ["exec-3"]}',
        ),
    )[1]

    outcome = client.heartbeat_batch([("exec-1", "lease-1"), ("exec-2", "lease-2")])

    assert outcome == (
        200,
        {
            "renewed": ["exec-1"],
            "lost": ["exec-2"],
            "settled": [],  # #590: 完成态分类随 batch 响应返回
            "cancelled_execution_ids": ["exec-3"],
        },
    )
    assert seen == [
        {
            "method": "POST",
            "path": "/api/agent-executions/heartbeats",
            "data": {
                "executions": [
                    {"execution_id": "exec-1", "lease_id": "lease-1"},
                    {"execution_id": "exec-2", "lease_id": "lease-2"},
                ]
            },
        }
    ]


def test_client_heartbeat_batch_returns_none_on_missing_endpoint() -> None:
    """pre-v5 Host 404/405 → None，调用方据此降级为逐执行心跳。"""
    client = agent_worker.Client("http://used")
    client.request = lambda *a, **k: (404, b"not found")  # type: ignore[method-assign]
    assert client.heartbeat_batch([("exec-1", "lease-1")]) is None
    client.request = lambda *a, **k: (405, b"method not allowed")  # type: ignore[method-assign]
    assert client.heartbeat_batch([]) is None


def test_client_heartbeat_batch_degrade_logs_lease_scale(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """>#5125358408 P2：降级到单拍时打一条规模提示——N × 5s 是滚动升级窗口
    内该 tick 的墙钟上限，让运维看到 N 而不是只有「降级了」。"""
    with caplog.at_level("INFO", logger="worker.host.heartbeat_ops"):
        client = agent_worker.Client("http://unused")
        client.request = lambda *a, **k: (404, b"not found")  # type: ignore[method-assign]
        assert (
            client.heartbeat_batch([("exec-1", "l1"), ("exec-2", "l2"), ("exec-3", "l3")]) is None
        )
    matches = [r for r in caplog.records if "degraded to single beats" in r.getMessage()]
    assert len(matches) == 1
    message = matches[0].getMessage()
    assert "3 leases" in message
    assert "5s" in message  # the per-tick ceiling: N × SINGLE_BEAT_TIMEOUT_SECONDS


def test_client_heartbeat_batch_rejects_error_status() -> None:
    client = agent_worker.Client("http://unused")
    client.request = lambda *a, **k: (500, b"boom")  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="batch heartbeat failed: HTTP 500"):
        client.heartbeat_batch([("exec-1", "lease-1")])


def test_client_heartbeat_batch_malformed_body_degrades_with_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """#501（PR #497 review）：200 + 畸形 body 当「本拍无信息」降级——不抛
    不重试（重试可能把批量心跳整体抖死），但必须留 warn 级日志：lost 被静默
    丢弃曾是零日志黑洞（恢复兜底是租约过期后的 Host 重调度）。"""
    client = agent_worker.Client("http://unused")
    client.request = lambda *a, **k: (200, b"<html>not json</html>")  # type: ignore[method-assign]

    outcome = client.heartbeat_batch([("exec-1", "lease-1"), ("exec-2", "lease-2")])

    # 降级为空 document（{} —— 消费侧对缺失键按空集处理），状态仍是 200。
    assert outcome == (200, {})
    # warn 级 print（worker 侧日志惯例 flush=True）必须出现，含截断的 body。
    captured = capsys.readouterr()
    assert "unparseable body" in captured.out
    assert "not json" in captured.out


# --- #546: 批量 claim client 面 -------------------------------------------------


def test_client_claim_batch_posts_split_pool_limits() -> None:
    """#546：批申请携带分池上限与总上限（分池批申请是本 issue 的对症形态）。"""
    client = agent_worker.Client("http://unused")
    seen: list[dict] = []
    client.request = lambda *a, **k: (  # type: ignore[method-assign]
        seen.append(json.loads(k["data"])),
        (
            200,
            b'{"claims": [{"execution_id": "e1", "node_key": "a"},'
            b' {"execution_id": "e2", "node_key": "b"}]}',
        ),
    )[1]

    claims = client.claim_batch("w1", 70, 4, limit=8, agent_limit=5, code_limit=3)

    assert [claim["execution_id"] for claim in claims] == ["e1", "e2"]
    assert seen == [
        {
            "worker_id": "w1",
            "max_concurrency": 70,
            "max_code_concurrency": 4,
            "limit": 8,
            "agent_limit": 5,
            "code_limit": 3,
        }
    ]


def test_client_claim_batch_empty_is_204() -> None:
    client = agent_worker.Client("http://unused")
    client.request = lambda *a, **k: (204, b"")  # type: ignore[method-assign]
    assert client.claim_batch("w1", 70, 4, limit=8, agent_limit=5, code_limit=3) == []


def test_client_claim_batch_wraps_single_claim_for_old_host() -> None:
    """混合舰队回落：pre-#546 Host 忽略批字段、照常返回单条 claim 对象——
    形状嗅探包成单元素列表，调用方退化为逐条领取。"""
    client = agent_worker.Client("http://unused")
    single = b'{"execution_id": "e1", "node_key": "a", "kind": "agent"}'
    client.request = lambda *a, **k: (200, single)  # type: ignore[method-assign]

    assert client.claim_batch("w1", 70, 4, limit=8, agent_limit=5, code_limit=3) == [
        {"execution_id": "e1", "node_key": "a", "kind": "agent"}
    ]


def test_client_claim_batch_error_family_matches_single_claim() -> None:
    client = agent_worker.Client("http://unused")
    client.request = lambda *a, **k: (409, b"unknown or revoked Agent Worker")  # type: ignore[method-assign]
    with pytest.raises(agent_worker.WorkerAuthError):
        client.claim_batch("w1", 70, 4, limit=8, agent_limit=5, code_limit=3)
    client.request = lambda *a, **k: (500, b"boom")  # type: ignore[method-assign]
    # #960：非 200 收口为 HostResponseError（仍是 RuntimeError 子类，旧契约不破）。
    with pytest.raises(HostResponseError, match="Agent claim failed: HTTP 500"):
        client.claim_batch("w1", 70, 4, limit=8, agent_limit=5, code_limit=3)
    assert issubclass(HostResponseError, RuntimeError)


def test_client_claim_maps_storage_backpressure_to_retryable_family() -> None:
    client = agent_worker.Client("http://unused")
    client.request = lambda *a, **k: (503, b'{"detail":"storage_backpressure"}')  # type: ignore[method-assign]
    with pytest.raises(StorageBackpressureError, match="storage_backpressure") as caught:
        client.claim_batch("w1", limit=1, agent_limit=1, code_limit=1)
    assert isinstance(caught.value, requests.RequestException)
    assert isinstance(caught.value, agent_worker.HOST_UNAVAILABLE_ERRORS)


@pytest.mark.parametrize(
    "body",
    [
        b"<html>502 Bad Gateway</html>",
        b"[]",
        b"null",
        b'{"claims": [1]}',
        # 对抗式 review（#960）：解码为对象但不合契约的 200——中间盒 JSON、
        # claims 为 null、claim 项缺 execution_id / node_key、深嵌套 JSON。
        b'{"error": "blocked by gateway"}',
        b'{"claims": null}',
        b'{"claims": [{"node_key": "a"}]}',
        b'{"claims": [{"execution_id": "e1"}]}',
        b"[" * 100_000,
    ],
)
def test_client_claim_batch_malformed_body_is_host_response_error(body: bytes) -> None:
    """#960：200 但 body 不可解码/形状不对（中间代理的 HTML、非对象 JSON、
    非对象 claim 项）是 Host 侧失常，收口为 HostResponseError 走 executor
    退避——不得以 ValueError/AttributeError/TypeError 原样逃逸，否则会被
    收窄后的 claim 循环当成编程错误致进程崩溃。"""
    client = agent_worker.Client("http://unused")
    client.request = lambda *a, **k: (200, body)  # type: ignore[method-assign]
    with pytest.raises(HostResponseError, match="Agent claim failed"):
        client.claim_batch("w1", 70, 4, limit=8, agent_limit=5, code_limit=3)
