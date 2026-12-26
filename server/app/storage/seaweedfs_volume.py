"""Unambiguous single-volume identity and two-sided vacuum capacity evidence."""

from __future__ import annotations

import http.client
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from server.app.services.seaweedfs_collection import (
    FetchJson,
    fetch_master_json,
    normalize_master_url,
)


class VacuumError(ValueError):
    pass


@dataclass(frozen=True)
class VolumeTarget:
    collection: str
    volume_id: int
    node: str
    disk_type: str
    disk_id: int
    size_bytes: int
    deleted_bytes: int
    compact_revision: int
    read_only: bool
    remote_tiered: bool

    @property
    def identity(self) -> tuple[str, int, str, str, int]:
        return (self.collection, self.volume_id, self.node, self.disk_type, self.disk_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "collection": self.collection,
            "volume_id": self.volume_id,
            "node": self.node,
            "disk_type": self.disk_type,
            "disk_id": self.disk_id,
            "size_bytes": self.size_bytes,
            "deleted_bytes_estimate": self.deleted_bytes,
            "compact_revision": self.compact_revision,
            "read_only": self.read_only,
            "remote_tiered": self.remote_tiered,
        }


@dataclass(frozen=True)
class VolumeFileState:
    actual_dat_bytes: int
    actual_idx_bytes: int
    vm_available_bytes: int
    temporary_files: tuple[str, ...] = ()


@dataclass(frozen=True)
class PreflightReport:
    target: VolumeTarget
    files: VolumeFileState
    host_available_bytes: int
    inflight_growth_allowance_bytes: int
    safety_reserve_bytes: int
    required_free_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target.to_dict(),
            "actual_dat_bytes": self.files.actual_dat_bytes,
            "actual_idx_bytes": self.files.actual_idx_bytes,
            "inflight_growth_allowance_bytes": self.inflight_growth_allowance_bytes,
            "safety_reserve_bytes": self.safety_reserve_bytes,
            "required_free_bytes": self.required_free_bytes,
            "vm_data_available_bytes": self.files.vm_available_bytes,
            "host_apfs_available_bytes": self.host_available_bytes,
            "deleted_byte_count_role": "garbage_estimate_only",
        }


TargetReader = Callable[[], VolumeTarget]
FileReader = Callable[[], VolumeFileState]
AvailableBytesReader = Callable[[], int]


def read_volume_target(
    master_url: str,
    collection: str,
    volume_id: int,
    *,
    fetch: FetchJson = lambda url: fetch_master_json(url),
) -> VolumeTarget:
    if type(volume_id) is not int or not 0 < volume_id <= 0xFFFFFFFF:
        raise VacuumError("volume ID must be one positive uint32")
    url = f"{normalize_master_url(master_url)}/vol/status"
    try:
        status = fetch(url)
    except (OSError, TypeError, ValueError, http.client.HTTPException):
        raise VacuumError("SeaweedFS status read failed") from None
    matches: list[VolumeTarget] = []
    for node, item in _iter_volumes(status):
        candidate = _volume_target(node, item)
        if candidate.volume_id == volume_id:
            matches.append(candidate)
    if len(matches) != 1:
        raise VacuumError("volume ID must resolve to exactly one master location")
    target = matches[0]
    if target.collection != collection:
        raise VacuumError("volume ID belongs to a different collection")
    if target.remote_tiered:
        raise VacuumError("remote-tiered volumes are not supported")
    return target


def build_preflight(
    *,
    target_reader: TargetReader,
    file_reader: FileReader,
    host_available_reader: AvailableBytesReader,
    inflight_growth_allowance_bytes: int,
    safety_reserve_bytes: int,
) -> PreflightReport:
    growth = _nonnegative(inflight_growth_allowance_bytes, "inflight growth allowance")
    reserve = _nonnegative(safety_reserve_bytes, "safety reserve")
    if reserve == 0:
        raise VacuumError("safety reserve must be positive")
    target = target_reader()
    files = file_reader()
    for name, value in (
        ("actual dat bytes", files.actual_dat_bytes),
        ("actual idx bytes", files.actual_idx_bytes),
        ("VM available bytes", files.vm_available_bytes),
    ):
        _nonnegative(value, name)
    if files.temporary_files:
        raise VacuumError("volume vacuum temporary state already exists")
    host_available = _nonnegative(host_available_reader(), "host available bytes")
    required = files.actual_dat_bytes + files.actual_idx_bytes + growth + reserve
    if files.vm_available_bytes < required:
        raise VacuumError("insufficient VM /data free space for vacuum")
    if host_available < required:
        raise VacuumError("insufficient host APFS free space for vacuum")
    return PreflightReport(target, files, host_available, growth, reserve, required)


def _iter_volumes(status: Any) -> list[tuple[str, Mapping[str, Any]]]:
    volumes_node = _optional_mapping(_mapping(status, "status").get("Volumes"), "Volumes")
    data_centers = _optional_mapping(
        _mapping(volumes_node, "Volumes").get("DataCenters"), "DataCenters"
    )
    records: list[tuple[str, Mapping[str, Any]]] = []
    for racks in _mapping(data_centers, "DataCenters").values():
        for nodes in _optional_mapping(racks, "rack").values():
            for node, volume_list in _optional_mapping(nodes, "node").items():
                if not isinstance(node, str) or not node:
                    raise VacuumError("invalid SeaweedFS node identity")
                if not isinstance(volume_list, list) and volume_list is not None:
                    raise VacuumError("invalid SeaweedFS volume list")
                for item in () if volume_list is None else volume_list:
                    records.append((node, _mapping(item, "volume")))
    return records


def _volume_target(node: str, item: Mapping[str, Any]) -> VolumeTarget:
    volume_id = _positive_int(item.get("Id"), "volume ID")
    collection = item.get("Collection")
    if not isinstance(collection, str):
        raise VacuumError("invalid SeaweedFS collection")
    remote_storage = item.get("RemoteStorageName", "")
    if not isinstance(remote_storage, str):
        raise VacuumError("invalid SeaweedFS remote storage identity")
    disk_type = item.get("DiskType")
    if disk_type is None or disk_type == "":
        disk_type = "hdd"
    if not isinstance(disk_type, str):
        raise VacuumError("invalid SeaweedFS disk type")
    return VolumeTarget(
        collection=collection,
        volume_id=volume_id,
        node=node,
        disk_type=disk_type,
        disk_id=_nonnegative(item.get("DiskId", 0), "disk ID"),
        size_bytes=_nonnegative(item.get("Size"), "volume Size"),
        deleted_bytes=_nonnegative(item.get("DeletedByteCount"), "DeletedByteCount"),
        compact_revision=_nonnegative(item.get("CompactRevision"), "CompactRevision"),
        read_only=_boolean(item.get("ReadOnly", False), "ReadOnly"),
        remote_tiered=bool(remote_storage),
    )


def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise VacuumError(f"invalid SeaweedFS {name}")
    return value


def _optional_mapping(value: Any, name: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    return _mapping(value, name)


def _positive_int(value: Any, name: str) -> int:
    result = _nonnegative(value, name)
    if result == 0 or result > 0xFFFFFFFF:
        raise VacuumError(f"invalid SeaweedFS {name}")
    return result


def _nonnegative(value: Any, name: str) -> int:
    if type(value) is not int or value < 0:
        raise VacuumError(f"invalid {name}")
    return value


def _boolean(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise VacuumError(f"invalid SeaweedFS {name}")
    return value
