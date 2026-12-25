"""Aggregated host/container/SeaweedFS observation for the admin ops API (#1696 P1)."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from server.app.configuration.storage_metrics import StorageMetricsConfig
from server.app.services.ops_metrics.storage_guard import GuardDecision, StorageGuard
from server.app.services.seaweedfs_collection import (
    SeaweedCollectionError,
    collect_seaweedfs_volumes,
    is_local_object_storage,
    resolve_master_url,
)
from server.app.settings import Settings
from server.app.storage.host_metrics import HostSampleError, HostStorageSample, read_host_sample

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _HostReading:
    applicable: bool = False
    recognized: bool = True
    up: bool | None = None
    stale: bool = False
    age_seconds: float | None = None
    sampled_at: str | None = None
    sample: HostStorageSample | None = None


class StorageMetricsService:
    def __init__(
        self,
        settings: Settings,
        *,
        config: StorageMetricsConfig,
        env: Mapping[str, str] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
        statvfs: Callable[[Path], Any] = os.statvfs,
        fetch_json: Callable[[str], Any] | None = None,
        cache_ttl_seconds: float = 5.0,
    ) -> None:
        self._settings = settings
        self._config = config
        self._env = dict(os.environ if env is None else env)
        self._now = now
        self._monotonic = monotonic
        self._statvfs = statvfs
        self._fetch_json = fetch_json
        self._cache_ttl_seconds = cache_ttl_seconds
        self._bucket = self._env.get("AGENT_LEGION_S3_BUCKET", "").strip()
        self._endpoint = self._env.get("AGENT_LEGION_S3_ENDPOINT", "").strip()
        self._local_storage = bool(self._bucket) and is_local_object_storage(
            self._endpoint, self._env
        )
        self._master_url = resolve_master_url(self._endpoint, self._env) if self._bucket else None
        self._container_metrics_applicable = (
            self._env.get("AGENT_LEGION_HOST_RUNTIME", "").strip() == "docker"
        )
        self._guard = StorageGuard(config)
        self._lock = threading.Lock()
        self._cached_at = 0.0
        self._cached: dict[str, Any] | None = None
        self._alert_signature: tuple[Any, ...] | None = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            monotonic = self._monotonic()
            if self._cached is not None and monotonic - self._cached_at < self._cache_ttl_seconds:
                return self._cached
            result, decision = self._collect()
            self._cached = result
            self._cached_at = monotonic
            self._log_transition(result, decision)
            return result

    def _collect(self) -> tuple[dict[str, Any], GuardDecision]:
        now = self._now().astimezone(UTC)
        host = self._read_host(now)
        container_up, container_available = self._read_container()
        seaweed_up, volumes = self._read_seaweed()
        guard_applicable = self._local_storage and (host.applicable or not host.recognized)
        decision = self._guard.classify(
            available_bytes=(
                host.sample.host_filesystem_available_bytes if host.sample is not None else None
            ),
            applicable=guard_applicable,
            recognized=host.recognized,
            collector_up=host.up,
            stale=host.stale,
        )
        alerts = list(decision.alerts)
        if container_up is False:
            alerts.append({"kind": "container_collector_unavailable", "severity": "warning"})
        if seaweed_up is False:
            alerts.append({"kind": "seaweedfs_collector_unavailable", "severity": "warning"})

        health: list[bool] = []
        if host.applicable:
            health.append(host.up is True and not host.stale)
        elif self._local_storage and not host.recognized:
            health.append(False)
        if container_up is not None:
            health.append(container_up)
        if seaweed_up is not None:
            health.append(seaweed_up)
        host_collector_up = None
        if host.up is not None:
            host_collector_up = host.up and not host.stale
        result = {
            "deployment": self._deployment(host),
            "storage_backend": self._storage_backend(),
            "host_metrics_applicable": host.applicable,
            "collector_up": all(health) if health else None,
            "host_collector_up": host_collector_up,
            "container_collector_up": container_up,
            "seaweedfs_collector_up": seaweed_up,
            "sample_age_seconds": host.age_seconds,
            "sampled_at": host.sampled_at or (now.isoformat() if health else None),
            "host_filesystem_available_bytes": self._host_metric(
                host, "host_filesystem_available_bytes"
            ),
            "container_filesystem_available_bytes": container_available,
            "docker_disk_image_allocated_bytes": self._host_metric(
                host, "docker_disk_image_allocated_bytes"
            ),
            "docker_disk_image_logical_bytes": self._host_metric(
                host, "docker_disk_image_logical_bytes"
            ),
            "seaweedfs_volumes": volumes,
            "storage_guard_state": decision.state,
            "storage_warning_available_bytes": self._config.warning_available_bytes,
            "storage_hard_available_bytes": self._config.hard_available_bytes,
            "storage_resume_available_bytes": self._config.resume_available_bytes,
            "alerts": alerts,
        }
        return result, decision

    def _read_host(self, now: datetime) -> _HostReading:
        expected = self._config.host_profile == "docker-desktop"
        if not self._local_storage or self._config.host_profile == "off":
            return _HostReading()
        try:
            sample = read_host_sample(self._config.sample_file)
        except (OSError, HostSampleError):
            return _HostReading(
                applicable=expected,
                recognized=expected,
                up=False if expected else None,
            )
        if sample.profile == "unsupported":
            return _HostReading(applicable=expected, up=False if expected else None)
        delta_seconds = (now - sample.sampled_at).total_seconds()
        age = max(0.0, delta_seconds)
        stale = delta_seconds < 0 or age >= self._config.stale_after_seconds
        return _HostReading(
            applicable=True,
            up=sample.collector_up,
            stale=stale,
            age_seconds=age,
            sampled_at=sample.sampled_at.isoformat(),
            sample=sample,
        )

    def _read_container(self) -> tuple[bool | None, int | None]:
        if not self._local_storage or not self._container_metrics_applicable:
            return None, None
        try:
            filesystem = self._statvfs(self._settings.data_dir)
            available = filesystem.f_bavail * filesystem.f_frsize
            if type(available) is not int or available < 0:
                raise ValueError("invalid container filesystem metric")
            return True, available
        except (AttributeError, OSError, OverflowError, ValueError):
            return False, None

    def _read_seaweed(self) -> tuple[bool | None, list[dict[str, int]] | None]:
        if self._master_url is None:
            return None, None
        try:
            kwargs = {"fetch": self._fetch_json} if self._fetch_json is not None else {}
            volumes = collect_seaweedfs_volumes(self._master_url, self._bucket, **kwargs)
            return True, volumes
        except SeaweedCollectionError:
            return False, None

    def _deployment(self, host: _HostReading) -> str:
        if not self._bucket:
            return "unconfigured"
        if self._local_storage:
            if host.applicable:
                return "docker_desktop"
            if not host.recognized:
                return "unknown"
            return self._storage_backend()
        return "external_seaweedfs" if self._master_url is not None else "external_s3"

    def _storage_backend(self) -> str:
        if not self._bucket:
            return "unconfigured"
        if not self._local_storage:
            return "seaweedfs" if self._master_url is not None else "external_s3"
        backend = self._env.get("AGENT_LEGION_LOCAL_S3_BACKEND", "seaweedfs").strip()
        return backend if backend in {"seaweedfs", "rustfs"} else "unknown"

    @staticmethod
    def _host_metric(host: _HostReading, name: str) -> int | None:
        return getattr(host.sample, name) if host.sample is not None else None

    def _log_transition(self, result: dict[str, Any], decision: GuardDecision) -> None:
        alerts = result["alerts"]
        signature = (
            result["deployment"],
            result["storage_guard_state"],
            tuple((alert["kind"], alert["severity"]) for alert in alerts),
        )
        if signature == self._alert_signature:
            return
        for alert in alerts:
            message = "storage observation alert: %s"
            if alert["severity"] == "info":
                logger.info(message, alert["kind"])
            else:
                logger.warning(message, alert["kind"])
        if self._alert_signature is not None and not alerts:
            logger.info("storage observation alerts cleared")
        if decision.resumed:
            logger.info("storage host watermark resumed; state=%s", decision.state)
        self._alert_signature = signature
