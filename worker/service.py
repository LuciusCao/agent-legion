#!/usr/bin/env python3
"""Local HTTP control plane and status UI for an Agent Legion Worker."""

from __future__ import annotations

import argparse
import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Query, Request

from worker import service_host_guard as host_guard
from worker.cli_args import default_state_dir
from worker.config_response import public_config_response
from worker.console_url import CONSOLE_URL_ENV, resolve_console_url
from worker.heartbeat_relay import start_heartbeat_relay, stop_heartbeat_relay
from worker.metrics_proxy import create_metrics_proxy_router
from worker.service_bind import embed_control_token
from worker.service_env import strip_proxy_env
from worker.service_models import WorkerConfigPayload
from worker.service_static import create_static_router
from worker.service_tokens import create_register_token_router
from worker.supervisor import WorkerConfigStore, WorkerSupervisor

logger = logging.getLogger(__name__)


# 四个容量参数（max_concurrency / max_code_concurrency /
# upload_max_concurrency / node_concurrency_limits）与 claim 开关全部热更：executor 主循环每轮
# 重读状态副本，调大立即放行新 claim、调小不杀在跑执行，新容量随下一次
# claim 上报 Host，无需重新注册或重启。code 容量 0→>0 的 velites 守卫由
# 循环内 hot_code_concurrency fail-closed 执行（缺失 velites 时拒绝热开
# 并打日志），不依赖重启预检。ramp_up（#471 冷启动爬坡）同为热更：改参数
# 调整下一次档位节奏、置 null 立即结束爬坡窗口。claim_batch_limit（#546
# 批领取上限）同为热更：下一轮批申请即按新值折算。node_concurrency_limits
# （#1158 节点级并发上限）与 artifact_spool_max_bytes / min_free_bytes
# 同为热更：下一次 claim 的声明与 spool 背压检查即使用新值。host_url
# / worker_id / disabled_runtimes 等进程级配置仍走重启路径（生效 runtimes
# 随重启重新探测）。
_HOT_CONFIG_FIELDS = {
    "artifact_spool_max_bytes",
    "artifact_spool_min_free_bytes",
    "claim_enabled",
    "max_concurrency",
    "max_code_concurrency",
    "node_concurrency_limits",
    "ramp_up",
    "upload_max_concurrency",
    "claim_batch_limit",
}


def _forget_previous_worker(config: dict[str, Any]) -> None:
    """改 worker_id 前的提示：Host 侧删除注册记录是 admin-only 操作。

    这里只记录一条日志，旧 worker_id 依赖 Host 的离线超时自然消失。"""
    if worker_id := str(config.get("worker_id", "")):
        logger.info(
            "worker_id 已从 %s 变更；旧注册记录需管理员在 Host UI 删除（离线后自然不再领取）",
            worker_id,
        )


def create_app(
    supervisor: WorkerSupervisor,
    ui_dir: Path,
    *,
    embed_token: bool = True,
    allowed_hosts: frozenset[str] | None = host_guard.LOOPBACK_HOSTS,
    trusted_origin: str | None = None,
) -> FastAPI:
    token = supervisor.store.control_token()

    async def require_token(request: Request) -> None:
        header = request.headers.get("authorization", "")
        if not secrets.compare_digest(header, f"Bearer {token}"):
            raise HTTPException(status_code=401, detail="missing or invalid control token")

    guarded = [Depends(require_token)]

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # #566 二期 relay 的生命周期锚在 service lifespan（PR #572 P2）：
        # supervisor.stop() 只停 executor；relay 线程必须先停（join 有界），
        # 否则 supervisor 生命周期反复会累积 relay 线程、且停后 relay 日志
        # 会把已 close 的滚动 sink 惰性重开。
        relay = start_heartbeat_relay(supervisor.store, getattr(supervisor, "_log", print))
        supervisor.start()
        try:
            yield
        finally:
            stop_heartbeat_relay(relay)
            supervisor.stop()

    app = FastAPI(title="Agent Legion Worker Service", version="1.0", lifespan=lifespan)
    # #923：Host / 来源校验先于全部路由；返回值是收紧后的内嵌判定（见 install_host_guard）。
    embed_token = host_guard.install_host_guard(app, allowed_hosts, trusted_origin, embed_token)
    # 静态资产面（index + 白名单 /assets，含 #493 P1-1 的 ui_assets 全等
    # 钉子）拆在 service_static；token 内嵌与否在此传参。
    app.include_router(create_static_router(ui_dir, token, embed_token=embed_token))

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/status", dependencies=guarded)
    def status() -> dict[str, Any]:
        return supervisor.status()

    @app.get("/api/config", dependencies=guarded)
    def get_config() -> dict[str, Any]:
        config = supervisor.store.read(require_identity=False)
        return public_config_response(supervisor, config)

    @app.put("/api/config", dependencies=guarded)
    def put_config(payload: WorkerConfigPayload) -> dict[str, Any]:
        try:
            fields = payload.model_dump(exclude_none=True)
            # #493 P2-1：exclude_none 吞显式 null——fields_set 区分缺省
            # （partial update 不触碰）与显式 null（写入禁用态），可空
            # 字段（ramp_up）的「禁用」才在 wire 上可表达。
            if "ramp_up" in payload.model_fields_set and payload.ramp_up is None:
                fields["ramp_up"] = None
            registration_token = fields.pop("register_token", None)
            previous = supervisor.store.read(require_identity=False)
            if fields.get("worker_id") not in (None, previous["worker_id"]):
                _forget_previous_worker(previous)
            config = supervisor.store.update_public(fields, registration_token=registration_token)
            changed = {field for field in fields if previous.get(field) != config.get(field)}
            restarted = bool(changed - _HOT_CONFIG_FIELDS or registration_token is not None)
            if restarted:
                supervisor.restart()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "config": public_config_response(supervisor, config),
            "status": supervisor.status(),
            "restarted": restarted,
        }

    @app.post("/api/restart", dependencies=guarded)
    def restart() -> dict[str, Any]:
        supervisor.restart()
        return supervisor.status()

    @app.get("/api/logs", dependencies=guarded)
    def logs(limit: int = Query(default=200, ge=1, le=500)) -> dict[str, list[str]]:
        return {"lines": supervisor.logs(limit)}

    app.include_router(create_metrics_proxy_router(supervisor), dependencies=guarded)
    app.include_router(create_register_token_router(supervisor, guarded))

    return app


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the Agent Legion Worker Service")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="可选 bootstrap：仅状态副本缺失时导入一次的种子配置（docker/远程部署用）",
    )
    # 与 workerctl 同源（#1106）：AGENT_WORKER_STATE_DIR > data/agent-worker-service。
    parser.add_argument("--state-dir", type=Path, default=default_state_dir())
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    # 必须在任何子进程派生之前：executor 与 agent 子进程继承本进程环境，
    # 代理 env 一旦漏进来，全部出网流量（LLM + backend 上传）会绕经本机
    # 代理进程；确需代理出口的部署在 worker.yaml 配置 proxy 字段显式声明。
    strip_proxy_env()
    # Worker 自报控制台地址（主控制台按 Worker 显示「控制台」入口）：只有本
    # 进程知道绑定地址，经 env 交给 executor 子进程在注册 labels 里上报；
    # 部署侧显式设置的 AGENT_WORKER_CONSOLE_URL 优先（见 worker/console_url.py）。
    console_url = resolve_console_url(args.host, args.port, os.environ)
    os.environ[CONSOLE_URL_ENV] = console_url
    worker_dir = Path(__file__).resolve().parent  # worker/ 包根（executor.py 与 ui/ 同级）
    store = WorkerConfigStore(
        args.state_dir.resolve(), args.config.resolve() if args.config is not None else None
    )
    supervisor = WorkerSupervisor(store, worker_dir / "executor.py")
    # #489：Docker 形态容器内必绑 0.0.0.0（端口映射前提），但真实暴露面由
    # compose 的宿主侧发布地址决定——AGENT_WORKER_UI_EFFECTIVE_BIND 经环境
    # 变量传入（与发布行同源插值）。未设置时（裸机/dev 形态）按进程 bind
    # 判定，行为与本改动前完全一致。
    effective_host = os.environ.get("AGENT_WORKER_UI_EFFECTIVE_BIND")
    app = create_app(
        supervisor,
        worker_dir / "ui",
        embed_token=embed_control_token(args.host, effective_host),
        **host_guard.guard_options(args.host, effective_host, console_url),
    )
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
