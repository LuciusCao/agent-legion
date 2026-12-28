"""Env-only configuration for host storage observation and admission (#1696 P1/P2)."""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

_HOST_PROFILE_ENV = "AGENT_LEGION_HOST_STORAGE_PROFILE"
_SAMPLE_FILE_ENV = "AGENT_LEGION_HOST_STORAGE_SAMPLE_FILE"
_STALE_AFTER_ENV = "AGENT_LEGION_STORAGE_SAMPLE_STALE_AFTER_SECONDS"
_WARNING_ENV = "AGENT_LEGION_STORAGE_WARNING_AVAILABLE_BYTES"
_HARD_ENV = "AGENT_LEGION_STORAGE_HARD_AVAILABLE_BYTES"
_RESUME_ENV = "AGENT_LEGION_STORAGE_RESUME_AVAILABLE_BYTES"


@dataclass(frozen=True)
class StorageMetricsConfig:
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
        cls,
        env: Mapping[str, str] | None = None,
        *,
        default_sample_file: Path,
    ) -> StorageMetricsConfig:
        source = os.environ if env is None else env
        profile = source.get(_HOST_PROFILE_ENV, "auto").strip() or "auto"
        if profile not in {"auto", "docker-desktop", "off"}:
            raise ValueError(f"{_HOST_PROFILE_ENV} must be auto, docker-desktop, or off")
        sample_file = Path(source.get(_SAMPLE_FILE_ENV, "").strip() or default_sample_file)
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
            sample_file=sample_file,
            host_profile=profile,
            stale_after_seconds=stale_after,
            warning_available_bytes=warning,
            hard_available_bytes=hard,
            resume_available_bytes=resume,
        )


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
