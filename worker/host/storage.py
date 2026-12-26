"""Worker-side native host storage admission, isolated from server imports."""

from __future__ import annotations

import json
import math
import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_HOST_PROFILE_ENV = "AGENT_LEGION_HOST_STORAGE_PROFILE"
_SAMPLE_FILE_ENV = "AGENT_LEGION_HOST_STORAGE_SAMPLE_FILE"
_STALE_AFTER_ENV = "AGENT_LEGION_STORAGE_SAMPLE_STALE_AFTER_SECONDS"
_WARNING_ENV = "AGENT_LEGION_STORAGE_WARNING_AVAILABLE_BYTES"
_HARD_ENV = "AGENT_LEGION_STORAGE_HARD_AVAILABLE_BYTES"
_RESUME_ENV = "AGENT_LEGION_STORAGE_RESUME_AVAILABLE_BYTES"
_MAX_SAMPLE_BYTES = 16 * 1024
_SAMPLE_KEYS = frozenset(
    {
        "schema_version",
        "profile",
        "collector_up",
        "sampled_at",
        "host_filesystem_available_bytes",
        "docker_disk_image_allocated_bytes",
        "docker_disk_image_logical_bytes",
    }
)
_METRIC_KEYS = frozenset(_SAMPLE_KEYS - {"schema_version", "profile", "collector_up", "sampled_at"})
_BLOCKED_STATES = frozenset({"hard", "unknown", "unavailable", "stale"})
HOST_METRICS_DIRNAME = "host-metrics"


class _HostSampleError(ValueError):
    pass


@dataclass(frozen=True)
class HostStorageConfig:
    sample_file: Path
    host_profile: str = "auto"
    stale_after_seconds: float = 120.0
    warning_available_bytes: int | None = None
    hard_available_bytes: int | None = None
    resume_available_bytes: int | None = None

    @property
    def thresholds_configured(self) -> bool:
        return self.warning_available_bytes is not None

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None, *, default_sample_file: Path
    ) -> HostStorageConfig:
        source = os.environ if env is None else env
        profile = source.get(_HOST_PROFILE_ENV, "auto").strip() or "auto"
        if profile not in {"auto", "docker-desktop", "off"}:
            raise ValueError(f"{_HOST_PROFILE_ENV} must be auto, docker-desktop, or off")
        stale_after = _positive_float(source, _STALE_AFTER_ENV, 120.0)
        warning = _optional_nonnegative_int(source, _WARNING_ENV)
        hard = _optional_nonnegative_int(source, _HARD_ENV)
        resume = _optional_nonnegative_int(source, _RESUME_ENV)
        if len({warning is None, hard is None, resume is None}) != 1:
            raise ValueError("storage warning, hard, and resume thresholds must be set together")
        if warning is not None and (
            hard is None or resume is None or hard >= warning or resume < warning
        ):
            raise ValueError("storage thresholds must satisfy hard < warning <= resume")
        return cls(
            sample_file=Path(source.get(_SAMPLE_FILE_ENV, "").strip() or default_sample_file),
            host_profile=profile,
            stale_after_seconds=stale_after,
            warning_available_bytes=warning,
            hard_available_bytes=hard,
            resume_available_bytes=resume,
        )


def host_storage_config(config: Mapping[str, Any]) -> HostStorageConfig:
    work_root = Path(str(config.get("work_root", "/var/lib/agent-legion-worker")))
    return HostStorageConfig.from_env(
        default_sample_file=work_root / HOST_METRICS_DIRNAME / "sample.json"
    )


@dataclass(frozen=True)
class _HostSample:
    profile: str
    collector_up: bool
    sampled_at: datetime
    available_bytes: int | None
    metrics_complete: bool


@dataclass(frozen=True)
class _Reading:
    applicable: bool = False
    recognized: bool = True
    up: bool | None = None
    stale: bool = False
    available_bytes: int | None = None
    unsupported: bool = False
    docker_sample: bool = False
    metrics_complete: bool = False


class HostStorageGuard:
    def __init__(
        self,
        config: HostStorageConfig,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._config = config
        self._now = now
        self._watermark_state = "normal"
        self._host_armed = False
        self._lock = threading.Lock()
        self._last_signature: tuple[str, bool] | None = None

    def blocked(self) -> bool:
        if not self._config.thresholds_configured:
            return False
        with self._lock:
            reading = self._read()
            if reading.applicable and reading.recognized and reading.docker_sample:
                self._host_armed = True
            state = self._classify(reading)
            blocked = self._config.thresholds_configured and state in _BLOCKED_STATES
            signature = (state, blocked)
            if signature != self._last_signature:
                if blocked:
                    print(
                        f"storage_backpressure paused new claims; state={state} retryable=true",
                        flush=True,
                    )
                elif self._last_signature is not None and self._last_signature[1]:
                    print(f"storage_backpressure resumed new claims; state={state}", flush=True)
                self._last_signature = signature
            return blocked

    def _read(self) -> _Reading:
        config = self._config
        expected = config.host_profile == "docker-desktop"
        if config.host_profile == "off":
            return _Reading()
        try:
            sample = _read_sample(config.sample_file)
        except (OSError, _HostSampleError):
            return _Reading(
                applicable=expected, recognized=expected, up=False if expected else None
            )
        if sample.profile == "unsupported":
            return _Reading(applicable=expected, up=False if expected else None, unsupported=True)
        now = self._now().astimezone(UTC)
        delta_seconds = (now - sample.sampled_at).total_seconds()
        return _Reading(
            applicable=True,
            up=sample.collector_up,
            stale=delta_seconds < 0 or delta_seconds >= config.stale_after_seconds,
            available_bytes=sample.available_bytes,
            docker_sample=True,
            metrics_complete=sample.metrics_complete,
        )

    def _classify(self, reading: _Reading) -> str:
        if reading.unsupported and self._host_armed:
            self._watermark_state = "hard"
            return "unavailable"
        if not reading.applicable and reading.recognized:
            self._watermark_state = "normal"
            return "not_applicable"
        if not reading.recognized:
            return "unknown"
        if not reading.up:
            return "unavailable"
        if reading.stale:
            return "stale"
        available = reading.available_bytes if reading.metrics_complete else None
        if available is None:
            return "unavailable"
        config = self._config
        if not config.thresholds_configured:
            self._watermark_state = "normal"
            return "normal"
        warning = config.warning_available_bytes
        hard = config.hard_available_bytes
        resume = config.resume_available_bytes
        assert warning is not None and hard is not None and resume is not None
        previous = self._watermark_state
        if available <= hard or (previous == "hard" and available < resume):
            current = "hard"
        elif available <= warning:
            current = "warning"
        else:
            current = "normal"
        self._watermark_state = current
        return current


_guards: dict[HostStorageConfig, HostStorageGuard] = {}
_guards_lock = threading.Lock()


def host_storage_blocked(config: HostStorageConfig) -> bool:
    with _guards_lock:
        guard = _guards.get(config)
        if guard is None:
            guard = HostStorageGuard(config)
            _guards[config] = guard
    return guard.blocked()


def _read_sample(path: Path) -> _HostSample:
    with path.open("rb") as stream:
        payload = stream.read(_MAX_SAMPLE_BYTES + 1)
    if len(payload) > _MAX_SAMPLE_BYTES:
        raise _HostSampleError("host sample is too large")
    try:
        value = json.loads(payload)
    except (UnicodeDecodeError, ValueError):
        raise _HostSampleError("invalid host sample JSON") from None
    if not isinstance(value, dict) or set(value) != _SAMPLE_KEYS:
        raise _HostSampleError("invalid host sample schema")
    if type(value.get("schema_version")) is not int or value["schema_version"] != 1:
        raise _HostSampleError("unsupported host sample schema")
    profile = value.get("profile")
    collector_up = value.get("collector_up")
    if (
        not isinstance(profile, str)
        or profile not in {"docker_desktop", "unsupported"}
        or type(collector_up) is not bool
    ):
        raise _HostSampleError("invalid host sample identity")
    sampled_at = _parse_timestamp(value.get("sampled_at"))
    metrics = {key: _sample_metric(value.get(key)) for key in _METRIC_KEYS}
    if not collector_up and any(metric is not None for metric in metrics.values()):
        raise _HostSampleError("failed host sample carries metrics")
    return _HostSample(
        profile,
        collector_up,
        sampled_at,
        metrics["host_filesystem_available_bytes"],
        all(metric is not None for metric in metrics.values()),
    )


def _parse_timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise _HostSampleError("invalid host sample timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        raise _HostSampleError("invalid host sample timestamp") from None
    if parsed.tzinfo is None:
        raise _HostSampleError("host sample timestamp lacks timezone")
    try:
        return parsed.astimezone(UTC)
    except OverflowError:
        raise _HostSampleError("invalid host sample timestamp") from None


def _sample_metric(value: Any) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise _HostSampleError("invalid host metric value")
    return value


def _optional_nonnegative_int(env: Mapping[str, str], name: str) -> int | None:
    raw = env.get(name, "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name} must be a non-negative integer") from None
    if value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _positive_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a finite positive number") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite positive number")
    return value
