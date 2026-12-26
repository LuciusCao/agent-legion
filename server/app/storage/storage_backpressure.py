"""Fail-closed host-sample admission for new storage-producing work (#1696 P2).

Claim/lease admission and ops storage snapshots call this guard. Observation
reads intentionally advance the same per-data_dir hysteresis. ``observe``
reads and classifies the current sample under one lock and returns the matching
reading/decision pair, so a delayed supplied reading cannot roll back a newer
hard watermark. Heartbeats, finishes and artifact transfers never call it.
Container filesystem readings are deliberately absent: a fresh native host
sample is the sole capacity signal.
"""

from __future__ import annotations

import logging
import math
import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from server.app.configuration.storage_metrics import StorageMetricsConfig
from server.app.services.ops_metrics.storage_guard import GuardDecision, StorageGuard
from server.app.services.seaweedfs_collection import is_local_object_storage
from server.app.storage.host_metrics import HostSampleError, HostStorageSample, read_host_sample

logger = logging.getLogger(__name__)

STORAGE_BACKPRESSURE = "storage_backpressure"
_BLOCKED_STATES = frozenset({"hard", "unknown", "unavailable", "stale"})


@dataclass(frozen=True)
class HostStorageReading:
    applicable: bool = False
    recognized: bool = True
    up: bool | None = None
    stale: bool = False
    age_seconds: float | None = None
    sampled_at: str | None = None
    sample: HostStorageSample | None = None
    unsupported: bool = False
    docker_sample: bool = False
    metrics_complete: bool = False


def read_host_storage(
    config: StorageMetricsConfig, *, local_storage: bool, now: datetime
) -> HostStorageReading:
    expected = config.host_profile == "docker-desktop"
    if not local_storage or config.host_profile == "off":
        return HostStorageReading()
    try:
        sample = read_host_sample(config.sample_file)
    except (OSError, HostSampleError):
        return HostStorageReading(
            applicable=expected,
            recognized=expected,
            up=False if expected else None,
        )
    if sample.profile == "unsupported":
        return HostStorageReading(
            applicable=expected, up=False if expected else None, unsupported=True
        )
    delta_seconds = (now - sample.sampled_at).total_seconds()
    age = max(0.0, delta_seconds)
    stale = delta_seconds < 0 or age >= config.stale_after_seconds
    return HostStorageReading(
        applicable=True,
        up=sample.collector_up,
        stale=stale,
        age_seconds=age,
        sampled_at=sample.sampled_at.isoformat(),
        sample=sample,
        docker_sample=True,
        metrics_complete=sample.metrics_complete,
    )


class StorageBackpressureError(RuntimeError):
    def __init__(self, state: str, retry_after_seconds: int) -> None:
        super().__init__(STORAGE_BACKPRESSURE)
        self.state = state
        self.retry_after_seconds = retry_after_seconds


class HostStorageBackpressure:
    """One process-local watermark state shared by claim and ops evaluation."""

    def __init__(
        self,
        config: StorageMetricsConfig,
        *,
        env: Mapping[str, str] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._config = config
        self._now = now
        source = dict(os.environ if env is None else env)
        self._local_storage = bool(source.get("AGENT_LEGION_S3_BUCKET", "").strip()) and (
            is_local_object_storage(source.get("AGENT_LEGION_S3_ENDPOINT", "").strip(), source)
        )
        self._guard = StorageGuard(config)
        self._host_armed = False
        self._lock = threading.Lock()
        self._last_signature: tuple[str, bool] | None = None
        self.retry_after_seconds = min(30, max(1, math.ceil(config.stale_after_seconds)))

    def evaluate(self) -> GuardDecision:
        if not self._config.thresholds_configured:
            return GuardDecision("normal", [])
        return self.observe()[1]

    def observe(self) -> tuple[HostStorageReading, GuardDecision]:
        with self._lock:
            now = self._now().astimezone(UTC)
            host = read_host_storage(self._config, local_storage=self._local_storage, now=now)
            return host, self._evaluate(host)

    def _evaluate(self, host: HostStorageReading) -> GuardDecision:
        if host.applicable and host.recognized and host.docker_sample:
            self._host_armed = True
        identity_degraded = host.unsupported and self._host_armed
        decision = self._guard.classify(
            available_bytes=(
                host.sample.host_filesystem_available_bytes
                if host.sample is not None and host.metrics_complete
                else None
            ),
            applicable=identity_degraded
            or (self._local_storage and (host.applicable or not host.recognized)),
            recognized=host.recognized,
            collector_up=False if identity_degraded else host.up,
            stale=host.stale,
        )
        if identity_degraded:
            self._guard.require_resume()
        blocked = self.blocks_new_work(decision)
        signature = (decision.state, blocked)
        if signature != self._last_signature:
            if blocked:
                logger.warning(
                    "storage_backpressure paused new work; state=%s retryable=true",
                    decision.state,
                )
            elif self._last_signature is not None and self._last_signature[1]:
                logger.info("storage_backpressure resumed new work; state=%s", decision.state)
            self._last_signature = signature
        return GuardDecision(decision.state, decision.alerts, decision.resumed, identity_degraded)

    def blocks_new_work(self, decision: GuardDecision) -> bool:
        return self._config.thresholds_configured and decision.state in _BLOCKED_STATES

    def new_work_allowed(self) -> bool:
        return not self.blocks_new_work(self.evaluate())

    def require_new_work(self) -> None:
        decision = self.evaluate()
        if self.blocks_new_work(decision):
            raise StorageBackpressureError(decision.state, self.retry_after_seconds)


_instances: dict[Path, HostStorageBackpressure] = {}
_instances_lock = threading.Lock()


def get_storage_backpressure(data_dir: Path) -> HostStorageBackpressure:
    key = data_dir.resolve()
    with _instances_lock:
        instance = _instances.get(key)
        if instance is None:
            config = StorageMetricsConfig.from_env(
                default_sample_file=key / "host-metrics" / "sample.json"
            )
            instance = HostStorageBackpressure(config)
            _instances[key] = instance
        return instance
