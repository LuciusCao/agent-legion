"""Spool and native-host storage configuration and claim-budget adapters."""

from __future__ import annotations

from concurrent.futures import Future
from pathlib import Path
from typing import Any

from shared.concurrency_limits import MAX_DYNAMIC_CONCURRENCY
from worker.host.storage import host_storage_blocked, host_storage_config
from worker.upload.spool import byte_budget


def normalize_spool_config(config: dict[str, Any]) -> int:
    upload = config.get("upload_max_concurrency")
    if (
        isinstance(upload, bool)
        or not isinstance(upload, int)
        or not 1 <= upload <= MAX_DYNAMIC_CONCURRENCY
    ):
        raise ValueError(f"上传并发数必须是 1 到 {MAX_DYNAMIC_CONCURRENCY} 的整数")
    config["artifact_spool_max_bytes"] = byte_budget(
        config["artifact_spool_max_bytes"], "artifact_spool_max_bytes"
    )
    config["artifact_spool_min_free_bytes"] = byte_budget(
        config["artifact_spool_min_free_bytes"], "artifact_spool_min_free_bytes", allow_zero=True
    )
    return upload


def load_spool_controls(config: dict[str, Any]) -> dict[str, Any]:
    from worker.upload.spool import (
        DEFAULT_ARTIFACT_SPOOL_MAX_BYTES,
        DEFAULT_ARTIFACT_SPOOL_MIN_FREE_BYTES,
    )

    return {
        "artifact_spool_max_bytes": byte_budget(
            config.get("artifact_spool_max_bytes", DEFAULT_ARTIFACT_SPOOL_MAX_BYTES),
            "artifact_spool_max_bytes",
        ),
        "artifact_spool_min_free_bytes": byte_budget(
            config.get("artifact_spool_min_free_bytes", DEFAULT_ARTIFACT_SPOOL_MIN_FREE_BYTES),
            "artifact_spool_min_free_bytes",
            allow_zero=True,
        ),
        "host_storage": host_storage_config(config),
    }


def pass_budget_with_spool(
    active: set[Future[None]],
    active_kinds: dict[Future[None], str],
    *,
    spool: tuple[Any, Path, Any],
    effective: int,
    targets: tuple[int, int],
    claim_enabled: bool,
    pool_deferred: set[str],
) -> tuple[dict[str, int], dict[str, int]]:
    from worker.claim_budget import pass_budget

    uploads, work_root, transfer = spool
    host_blocked = transfer.host_storage is not None and host_storage_blocked(transfer.host_storage)
    spool_blocked = uploads.spool_backpressure(
        work_root,
        max_bytes=transfer.artifact_spool_max_bytes,
        min_free_bytes=transfer.artifact_spool_min_free_bytes,
    )
    return pass_budget(
        active,
        active_kinds,
        effective=effective,
        targets=targets,
        claim_enabled=claim_enabled,
        pool_deferred=pool_deferred,
        upload_depth=uploads.depth,
        backlog=transfer.upload_backlog_limit,
        artifact_spool_blocked=spool_blocked,
        host_storage_blocked=host_blocked,
    )
