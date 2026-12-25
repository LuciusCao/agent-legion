"""Allowlisted public contract for read-only storage observation."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class StorageAlert(BaseModel):
    kind: str
    severity: Literal["info", "warning", "critical"]


class SeaweedVolumeMetrics(BaseModel):
    volume_id: int
    replica: int
    size_bytes: int
    deleted_bytes: int
    compact_revision: int


class OpsStorageResponse(BaseModel):
    deployment: str
    storage_backend: str
    host_metrics_applicable: bool
    collector_up: bool | None
    host_collector_up: bool | None
    container_collector_up: bool | None
    seaweedfs_collector_up: bool | None
    sample_age_seconds: float | None
    sampled_at: str | None
    host_filesystem_available_bytes: int | None
    container_filesystem_available_bytes: int | None
    docker_disk_image_allocated_bytes: int | None
    docker_disk_image_logical_bytes: int | None
    seaweedfs_volumes: list[SeaweedVolumeMetrics] | None
    storage_guard_state: Literal[
        "normal",
        "warning",
        "hard",
        "stale",
        "unavailable",
        "unknown",
        "not_applicable",
    ]
    storage_warning_available_bytes: int | None
    storage_hard_available_bytes: int | None
    storage_resume_available_bytes: int | None
    alerts: list[StorageAlert]
