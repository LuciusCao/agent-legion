"""Cross-side protocol constant synchronization.

The registration protocol versions live once in shared/protocol.py (the
worker image ships shared/); both the Worker declaration and the Host
contract default must derive from that single copy. Before this module the
two sides carried independent literals with "bump both together" comments
and no test noticed drift.

#282 extends the same discipline to the mirrors that cannot collapse into
one import: the auth-failure marker path (node_sdk must stay
import-self-contained — the code bundle ships only the workspace_libs
snapshot into the sandbox) and the kind='code' result-metadata key set
(shared.CODE_RESULT_METADATA_KEYS: written by the Worker's
prepare_code_result, read by the Host's parse_result_metadata).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from shared.code_sandbox import CODE_RESULT_METADATA_KEYS
from shared.protocol import (
    AGENT_MATERIAL_PROTOCOL_VERSION,
    ARTIFACT_UPLOAD_REFRESH_PROTOCOL_VERSION,
    CODE_PROTOCOL_VERSION,
    MATERIAL_ETAG_PROTOCOL_VERSION,
    MODEL_RUNTIME_PROTOCOL_VERSION,
    PROTOCOL_VERSION,
    SHARED_RESOURCE_PROTOCOL_VERSION,
)
from worker.host.client import Client
from worker.host.errors import WorkerAuthError

pytestmark = pytest.mark.no_db


def test_worker_declared_version_is_latest_shared() -> None:
    assert Client.__module__  # import sanity
    from worker.host.client import PROTOCOL_VERSION as worker_declared

    assert worker_declared is PROTOCOL_VERSION
    assert PROTOCOL_VERSION == ARTIFACT_UPLOAD_REFRESH_PROTOCOL_VERSION
    assert ARTIFACT_UPLOAD_REFRESH_PROTOCOL_VERSION == 10
    assert AGENT_MATERIAL_PROTOCOL_VERSION == 9
    assert ARTIFACT_UPLOAD_REFRESH_PROTOCOL_VERSION > AGENT_MATERIAL_PROTOCOL_VERSION
    assert AGENT_MATERIAL_PROTOCOL_VERSION > SHARED_RESOURCE_PROTOCOL_VERSION
    assert SHARED_RESOURCE_PROTOCOL_VERSION > MATERIAL_ETAG_PROTOCOL_VERSION


def test_batch_heartbeat_limit_mirrors_host_contract() -> None:
    """#352：Worker 侧批量上限镜像 Host 契约上限（MAX_BATCH_HEARTBEATS），
    两侧漂移会让 Worker 的分片边界与 Host 的 422 边界错位（Worker 按自己
    的值分片，一片超过 Host 上限就整片 422）。"""
    from server.app.agent_broker.heartbeat_batch import (
        MAX_BATCH_HEARTBEATS as host_limit,
    )
    from worker.execution.heartbeat_batch import (
        MAX_BATCH_HEARTBEATS as worker_limit,
    )

    assert host_limit == worker_limit


def test_host_contract_default_matches_shared() -> None:
    from server.app.routes.agent_workers_contracts import RegisterAgentWorkerResponse

    field = RegisterAgentWorkerResponse.model_fields["host_protocol_version"]
    assert field.default == PROTOCOL_VERSION


@pytest.mark.parametrize(
    ("host_version", "accepted"),
    [
        (AGENT_MATERIAL_PROTOCOL_VERSION, False),
        (ARTIFACT_UPLOAD_REFRESH_PROTOCOL_VERSION, True),
    ],
    ids=["v9-host", "v10-host"],
)
def test_protocol_v10_registration_requires_host_first(host_version: int, accepted: bool) -> None:
    client = Client("http://unused")
    body = json.dumps(
        {
            "worker_token": "tok",
            "host_protocol_version": host_version,
            "allowed_workspaces": [],
        }
    ).encode()
    client.request = lambda *args, **kwargs: (201, body)  # type: ignore[method-assign]
    config = {"worker_id": "w1", "runtimes": [], "max_concurrency": 1}

    if accepted:
        assert client.register(config, ["token"])["host_protocol_version"] == PROTOCOL_VERSION
        assert client.token == "tok"
    else:
        with pytest.raises(WorkerAuthError, match="upgrade Host before Worker"):
            client.register(config, ["token"])
        assert client.token == ""


def test_pre_v10_worker_gets_no_upload_refresh_on_v10_host() -> None:
    from server.app.routes.agent_worker_heartbeat_refresh import refreshed_uploads
    from server.app.routes.agent_workers_contracts import AgentHeartbeatRequest

    def fail_on_refresh(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("pre-v10 upload refresh must be gated before broker access")

    assert (
        refreshed_uploads(
            fail_on_refresh,
            fail_on_refresh,
            execution_id="exec-1",
            worker={"worker_id": "w1", "protocol_version": AGENT_MATERIAL_PROTOCOL_VERSION},
            lease_id="lease-1",
            payload=AgentHeartbeatRequest(artifact_uploads=True),
        )
        is None
    )


def test_pre_v10_upgrade_documentation_requires_complete_old_version_drain() -> None:
    """Offline file placement cannot preserve leases through the Host startup sweep."""
    root = Path(__file__).resolve().parents[2]
    documents = (
        "shared/protocol.py",
        "docs/remote-execution-runbook.md",
        "docs/materials-storage-deployment.md",
        "docs/agent-worker-deployment.md",
        "docs/architecture/architecture-evidence-matrix.md",
        "docs/architecture/execution-generation.md",
        "docs/architecture/materials-and-runs.md",
        "CHANGELOG.md",
        "docs/releases/release-notes-v0.10.0.md",
        "docs/releases/worker-release-notes-v0.10.0.md",
        "docs/releases/production-rehearsal-v0.10.0.md",
    )
    forbidden = (
        "pre-stag",
        "预安置",
        "spool_path",
        "go-1.5",
        "路径 b",
        "spool a/b",
        "a/b 选择",
        "stopped-worker migration",
        "with retained spool",
        "two supported paths",
        "§1.4b",
    )
    required = (
        "drain",
        "upload_pending.json",
        "upload_queued_count=0",
        "upload_active_count=0",
        "no-go",
    )
    for relative in documents:
        text = (root / relative).read_text(encoding="utf-8").lower()
        for phrase in forbidden:
            assert phrase not in text, f"{relative} retains unsafe offline spool path: {phrase}"
        for phrase in required:
            assert phrase in text, f"{relative} lacks mandatory drain evidence: {phrase}"


def test_server_registry_constants_match_shared() -> None:
    from server.app.agent_control.registry import (
        CODE_PROTOCOL_VERSION as server_code,
    )
    from server.app.agent_control.registry import (
        MODEL_RUNTIME_PROTOCOL_VERSION as server_model_runtime,
    )

    assert server_code is CODE_PROTOCOL_VERSION
    assert server_model_runtime is MODEL_RUNTIME_PROTOCOL_VERSION


def test_pydantic_default_binding_is_stable() -> None:
    # The contract default binds the shared constant at class-creation time;
    # a plain literal regression (host_protocol_version: int = 4) would keep
    # passing the value check above only until the shared constant bumps —
    # assert identity of the annotation source instead.
    from server.app.routes.agent_workers_contracts import (
        RegisterAgentWorkerResponse as Response,
    )

    assert issubclass(Response, BaseModel)
    assert Response.model_fields["host_protocol_version"].default is PROTOCOL_VERSION


# --- #282: 无守卫的镜像契约 -------------------------------------------------
#
# 两处「镜像常量 + keep-in-sync 注释」此前没有测试断言两侧相等，一旦
# str 版漂移，auth 失败上报静默失效；metadata 键漂移则跨进程字段消失。


def test_auth_failure_marker_path_mirrors_node_sdk() -> None:
    """shared 的 marker 路径（str）必须与 node_sdk 的 Path 拼接结果一致。

    node_sdk 不能 import shared（代码 bundle 只带 workspace_libs 快照进沙箱，
    SDK 必须自包含），所以镜像只能靠这个测试守：shared 是相对路径 str、
    node_sdk 是 ``Path(NODE_RUNTIME_DIR) / AUTH_FAILURE_MARKER``，断言的是
    「拼出来的最终路径一致」——Worker 侧 code_runner / Host 侧
    _code_runtime 各自拿自己那份定义 join 到 job_dir 上，路径不等就互相
    读不到对方的 marker（unlink 预清 + 读取两侧都要成立）。
    #1355：marker 名按 execution_id 命名空间化，per-execution 路径函数
    同样双镜像（shared.code_contract / node_sdk），一并钉死。"""
    from shared.code_sandbox import AUTH_FAILURE_MARKER_PATH as shared_marker
    from shared.code_sandbox import auth_failure_marker_path as shared_marker_path
    from workspace_libs.node_sdk import (
        AUTH_FAILURE_MARKER_PATH as sdk_marker,
    )
    from workspace_libs.node_sdk import NODE_RUNTIME_DIR
    from workspace_libs.node_sdk import auth_failure_marker_path as sdk_marker_path

    # shared 侧：纯相对路径 str，供 Path / str 两种 join 用。
    assert not Path(shared_marker).is_absolute()
    assert Path(shared_marker) == sdk_marker
    # join 语义也要一致（code_runner: job_dir / auth_failure_marker_path(...)）。
    job_dir = Path("/work/exec-1/job")
    assert job_dir / shared_marker == job_dir / NODE_RUNTIME_DIR / "auth_failure"
    # per-execution 形态（#1355）：带 execution_id 走唯一名，空值回退 legacy 固定名。
    for execution_id in ("exec-1", "550e8400-e29b-41d4-a716-446655440000"):
        assert job_dir / shared_marker_path(execution_id) == job_dir / sdk_marker_path(execution_id)
        assert Path(shared_marker_path(execution_id)).name == f"auth_failure-{execution_id}"
    assert shared_marker_path("") == shared_marker
    assert sdk_marker_path("") == sdk_marker


def test_code_result_metadata_keys_match_prepare_code_result(tmp_path: Path) -> None:
    """worker 的 prepare_code_result 产出的键集 == shared 契约常量。

    直接按函数结构断言（不起真实沙箱）：一条无 auth 上报的完整路径产出
    恒在键；带 auth_failure_connection 的产出补上可选键。code_result 为空
    dict 的降级路径（prepare 失败兜底）同样落在契约内。"""
    from shared.code_sandbox import CODE_RESULT_METADATA_KEYS as keys
    from worker.result_archive import prepare_code_result
    from worker.upload.queue import UploadTask

    execution_dir = tmp_path / "exec-1"
    execution_dir.mkdir()

    def _task(code_result: dict[str, Any] | None) -> UploadTask:
        return UploadTask(
            execution_id="exec-1",
            lease_id="lease-1",
            execution_dir=execution_dir,
            node_key="node_a",
            status_fields={"node_key": "node_a"},
            kind="process",
            exec_kind="code",
            code_result=code_result,
            exit_code=0,
            expected_outputs=("output.json",),
            command=("/usr/bin/velites", "sandbox", "wrap"),
        )

    always_present = keys - {"auth_failure_connection"}
    metadata, _, _ = prepare_code_result(_task({"status": "completed", "error_message": ""}))
    assert set(metadata) == always_present

    metadata_auth, _, _ = prepare_code_result(
        _task({"status": "completed", "error_message": "", "auth_failure_connection": "cms-main"})
    )
    assert set(metadata_auth) == keys
    assert metadata_auth["auth_failure_connection"] == "cms-main"

    metadata_empty, _, _ = prepare_code_result(_task(None))
    assert set(metadata_empty) == always_present
    assert metadata_empty["status"] == "failed"


def test_host_metadata_reader_consumes_all_code_result_keys() -> None:
    """Host 读取方（parse_result_metadata）认得契约全集：worker 按常量写出的
    每个键都能被解析进 outcome/record，不静默丢字段。反向（host 收一个
    缺恒在键的载荷走默认值）不在本守卫范围——契约是「worker 写什么」。"""
    from server.app.routes.agent_worker_results import parse_result_metadata

    payload = {
        "status": "failed",
        "exit_code": 124,
        "error_message": "code node timed out",
        "command": ["/usr/bin/velites", "sandbox", "wrap"],
        "output_artifacts": {},
        "auth_failure_connection": "cms-main",
    }
    assert set(payload) == set(CODE_RESULT_METADATA_KEYS)
    outcome, record = parse_result_metadata(json.dumps(payload))
    assert outcome.status == "failed"
    assert outcome.exit_code == 124
    assert outcome.error_message == "code node timed out"
    assert outcome.command == ("/usr/bin/velites", "sandbox", "wrap")
    assert outcome.output_artifacts == {}
    assert outcome.auth_failure_connection == "cms-main"
    assert record["auth_failure_connection"] == "cms-main"
