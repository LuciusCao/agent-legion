"""Native, read-only Docker Desktop host metrics and their sanitized sample file."""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HOST_SAMPLE_SCHEMA_VERSION = 1
MAX_HOST_SAMPLE_BYTES = 16 * 1024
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
_METRIC_KEYS = tuple(
    sorted(_SAMPLE_KEYS - {"schema_version", "profile", "collector_up", "sampled_at"})
)


class HostSampleError(ValueError):
    pass


@dataclass(frozen=True)
class HostStorageSample:
    profile: str
    collector_up: bool
    sampled_at: datetime
    host_filesystem_available_bytes: int | None = None
    docker_disk_image_allocated_bytes: int | None = None
    docker_disk_image_logical_bytes: int | None = None

    @property
    def metrics_complete(self) -> bool:
        return all(
            metric is not None
            for metric in (
                self.host_filesystem_available_bytes,
                self.docker_disk_image_allocated_bytes,
                self.docker_disk_image_logical_bytes,
            )
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": HOST_SAMPLE_SCHEMA_VERSION,
            "profile": self.profile,
            "collector_up": self.collector_up,
            "sampled_at": self.sampled_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "host_filesystem_available_bytes": self.host_filesystem_available_bytes,
            "docker_disk_image_allocated_bytes": self.docker_disk_image_allocated_bytes,
            "docker_disk_image_logical_bytes": self.docker_disk_image_logical_bytes,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> HostStorageSample:
        if set(value) != _SAMPLE_KEYS or type(value.get("schema_version")) is not int:
            raise HostSampleError("invalid host sample schema")
        if value["schema_version"] != HOST_SAMPLE_SCHEMA_VERSION:
            raise HostSampleError("unsupported host sample schema")
        profile = value.get("profile")
        collector_up = value.get("collector_up")
        if (
            not isinstance(profile, str)
            or profile not in {"docker_desktop", "unsupported"}
            or type(collector_up) is not bool
        ):
            raise HostSampleError("invalid host sample identity")
        sampled_at = _parse_timestamp(value.get("sampled_at"))
        metrics = {key: _optional_nonnegative_int(value.get(key)) for key in _METRIC_KEYS}
        if not collector_up and any(metric is not None for metric in metrics.values()):
            raise HostSampleError("failed host sample carries metrics")
        return cls(
            profile=profile,
            collector_up=collector_up,
            sampled_at=sampled_at,
            **metrics,
        )


def default_docker_disk_image(home: Path | None = None) -> Path:
    base = Path.home() if home is None else home
    return base / "Library/Containers/com.docker.docker/Data/vms/0/data/Docker.raw"


def collect_host_sample(
    *,
    disk_image: Path | None = None,
    platform_system: str | None = None,
    home: Path | None = None,
    now: datetime | None = None,
    lstat_fn: Callable[[Path], Any] = os.lstat,
    statvfs_fn: Callable[[Path], Any] = os.statvfs,
) -> HostStorageSample:
    sampled_at = (now or datetime.now(UTC)).astimezone(UTC)
    if (platform_system or sys.platform) != "darwin":
        return HostStorageSample("unsupported", False, sampled_at)
    path = disk_image or default_docker_disk_image(home)
    try:
        if path.name != "Docker.raw":
            raise ValueError("unexpected disk image name")
        metadata = lstat_fn(path)
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("disk image is not a regular file")
        filesystem = statvfs_fn(path.parent)
        available = _nonnegative_int(filesystem.f_bavail * filesystem.f_frsize)
        allocated = _nonnegative_int(metadata.st_blocks * 512)
        logical = _nonnegative_int(metadata.st_size)
    except (AttributeError, OSError, OverflowError, ValueError):
        return HostStorageSample("docker_desktop", False, sampled_at)
    return HostStorageSample(
        "docker_desktop",
        True,
        sampled_at,
        host_filesystem_available_bytes=available,
        docker_disk_image_allocated_bytes=allocated,
        docker_disk_image_logical_bytes=logical,
    )


def read_host_sample(path: Path) -> HostStorageSample:
    with path.open("rb") as stream:
        payload = stream.read(MAX_HOST_SAMPLE_BYTES + 1)
    if len(payload) > MAX_HOST_SAMPLE_BYTES:
        raise HostSampleError("host sample is too large")
    try:
        value = json.loads(payload)
    except (UnicodeDecodeError, ValueError):
        raise HostSampleError("invalid host sample JSON") from None
    if not isinstance(value, dict):
        raise HostSampleError("invalid host sample JSON")
    return HostStorageSample.from_dict(value)


def write_host_sample(path: Path, sample: HostStorageSample) -> None:
    payload = json.dumps(sample.to_dict(), sort_keys=True, separators=(",", ":")).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".host-sample-", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(0o600)
        temporary.replace(path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def _parse_timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise HostSampleError("invalid host sample timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        raise HostSampleError("invalid host sample timestamp") from None
    if parsed.tzinfo is None:
        raise HostSampleError("host sample timestamp lacks timezone")
    try:
        return parsed.astimezone(UTC)
    except OverflowError:
        raise HostSampleError("invalid host sample timestamp") from None


def _optional_nonnegative_int(value: Any) -> int | None:
    if value is None:
        return None
    return _nonnegative_int(value)


def _nonnegative_int(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise HostSampleError("invalid host metric value")
    return value
