"""Request models for the local Worker control service."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class WorkerConfigPayload(BaseModel):
    """Partial update：仅提交的字段会被更新，未提供的字段保持现状。

    extra="forbid"：退役字段（如旧版 opt-in 的 `runtimes`）与笔误字段一律
    422 fail-fast，不留静默忽略（issue #254）。"""

    model_config = ConfigDict(extra="forbid")

    claim_enabled: bool | None = None
    host_url: str | None = None
    worker_id: str | None = None
    name: str | None = None
    # 反选停用（issue #254）：生效 runtimes = 本机探测到的已安装集合 − 本字段。
    disabled_runtimes: list[str] | None = None
    max_concurrency: int | None = None
    max_code_concurrency: int | None = None
    # 节点级并发上限（#1158）：{node_key: 正整数}，机器资源保护层；
    # 热更新生效（下一次 claim 即按新映射声明给 Host）。
    node_concurrency_limits: dict[str, int] | None = None
    upload_max_concurrency: int | None = None
    artifact_spool_max_bytes: int | None = Field(default=None, ge=1)
    artifact_spool_min_free_bytes: int | None = Field(default=None, ge=0)
    models: list[dict[str, str]] | None = None
    labels: dict[str, str] | None = None
    poll_interval_seconds: float | None = None
    heartbeat_interval_seconds: float | None = None
    shutdown_grace_seconds: float | None = None
    # 出网代理（#444）：空串/未填 = 直连（默认）；http(s)/socks5(h) URL =
    # executor 与 agent 子进程出网经代理。变更走重启路径生效。
    proxy: str | None = None
    # 冷启动容量爬坡（#471）：null/缺省 = 禁用；对象形如
    # {"initial": 64, "step": 64, "interval_seconds": 120}，热更新生效。
    ramp_up: dict[str, Any] | None = None
    # 批领取上限（#546）：一次 claim 往返最多领多少个执行（分池各不超过
    # 该值）；1 = 逐条领取（0.7.3 行为）。热更新生效。
    claim_batch_limit: int | None = Field(default=None, ge=1, le=256)
    # 兼容通道：等价于向 /api/register-tokens 添加一个 token（老客户端/脚本）。
    register_token: str | None = None


class RegisterTokenPayload(BaseModel):
    """添加一个 Host 签发的 scoped 注册 token（明文仅写入，永不回显）。"""

    register_token: str
