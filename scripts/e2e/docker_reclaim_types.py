"""Shared evidence contracts for the Docker reclaim CLI and its operation adapters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

RECLAIM_DIGEST = "sha256:8b26e45c51632fd78131f3bddca76122bebc1dd8376f16dd26f769c7f33121fd"
RECLAIM_IMAGE = f"docker/desktop-reclaim-space@{RECLAIM_DIGEST}"
RECLAIM_ENTRYPOINT = ("/usr/bin/nsenter1", "/sbin/fstrim", "/var/lib/docker")


class ReclaimError(ValueError):
    pass


@dataclass(frozen=True)
class FileIdentity:
    device: int
    inode: int

    def __post_init__(self) -> None:
        if type(self.device) is not int or type(self.inode) is not int:
            raise ReclaimError("file identity is incomplete")
        if self.device < 0 or self.inode <= 0:
            raise ReclaimError("file identity is invalid")

    def __str__(self) -> str:
        return f"{self.device}:{self.inode}"


@dataclass(frozen=True)
class IsolationEvidence:
    context: str
    socket: FileIdentity
    protected_socket: FileIdentity | None
    raw: FileIdentity
    protected_raw: FileIdentity | None
    reclaim_digest: str
    reclaim_platforms: tuple[tuple[str, str], ...]
    dedicated_host: bool = False


@dataclass(frozen=True)
class SpaceSample:
    raw: FileIdentity
    raw_allocated_bytes: int
    host_used_bytes: int
    host_available_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_identity": str(self.raw),
            "raw_allocated_bytes": self.raw_allocated_bytes,
            "host_used_bytes": self.host_used_bytes,
            "host_available_bytes": self.host_available_bytes,
        }


@dataclass(frozen=True)
class GarbageEvidence:
    keys: tuple[str, ...]
    bytes_written: int


@dataclass(frozen=True)
class CanaryEvidence:
    phase: str
    operations: tuple[str, ...]
