from __future__ import annotations

import pytest

from server.app.storage.seaweedfs_volume import (
    VacuumError,
    VolumeFileState,
    build_preflight,
    read_volume_target,
)

pytestmark = pytest.mark.no_db


def _volume(
    volume_id: int = 7,
    *,
    collection: str = "bucket",
    size: int = 1000,
    deleted: int = 400,
    revision: int = 3,
    remote: str = "",
) -> dict:
    return {
        "Id": volume_id,
        "Collection": collection,
        "Size": size,
        "DeletedByteCount": deleted,
        "CompactRevision": revision,
        "ReadOnly": False,
        "DiskType": "hdd",
        "DiskId": 2,
        "RemoteStorageName": remote,
    }


def _status(*volumes: dict, node: str = "node-a:8080") -> dict:
    return {"Volumes": {"DataCenters": {"dc": {"rack": {node: list(volumes)}}}}}


def _files(**overrides: object) -> VolumeFileState:
    values = {
        "actual_dat_bytes": 1000,
        "actual_idx_bytes": 40,
        "vm_available_bytes": 10_000,
        "temporary_files": (),
    }
    values.update(overrides)
    return VolumeFileState(**values)  # type: ignore[arg-type]


def test_master_identity_and_actual_budget_ignore_deleted_byte_count() -> None:
    target = read_volume_target(
        "http://master:9333", "bucket", 7, fetch=lambda _: _status(_volume(deleted=999999))
    )
    report = build_preflight(
        target_reader=lambda: target,
        file_reader=lambda: _files(actual_dat_bytes=1100, actual_idx_bytes=60),
        host_available_reader=lambda: 2260,
        inflight_growth_allowance_bytes=100,
        safety_reserve_bytes=1000,
    )

    assert target.identity == ("bucket", 7, "node-a:8080", "hdd", 2)
    assert target.size_bytes == 1000
    assert target.deleted_bytes == 999999
    assert report.required_free_bytes == 1100 + 60 + 100 + 1000
    assert report.host_available_bytes == report.required_free_bytes
    assert report.to_dict()["deleted_byte_count_role"] == "garbage_estimate_only"


def test_duplicate_or_replicated_volume_id_is_not_an_unambiguous_target() -> None:
    for status in (
        _status(_volume(), _volume()),
        {
            "Volumes": {
                "DataCenters": {
                    "dc": {
                        "rack": {
                            "node-a:8080": [_volume()],
                            "node-b:8080": [_volume()],
                        }
                    }
                }
            }
        },
        _status(_volume(), _volume(collection="other")),
    ):
        with pytest.raises(VacuumError, match="exactly one"):
            read_volume_target("http://master:9333", "bucket", 7, fetch=lambda _, s=status: s)


def test_missing_wrong_collection_and_remote_targets_fail_closed() -> None:
    cases = [
        (_status(_volume(volume_id=8)), "exactly one"),
        (_status(_volume(collection="other")), "different collection"),
        (_status(_volume(remote="s3")), "remote-tiered"),
    ]
    for status, message in cases:
        with pytest.raises(VacuumError, match=message):
            read_volume_target("http://master:9333", "bucket", 7, fetch=lambda _, s=status: s)


def test_unrelated_remote_volume_does_not_hide_local_target() -> None:
    target = read_volume_target(
        "http://master:9333",
        "bucket",
        7,
        fetch=lambda _: _status(_volume(), _volume(volume_id=8, collection="other", remote="s3")),
    )
    assert target.volume_id == 7
    assert not target.remote_tiered


@pytest.mark.parametrize(
    ("files", "host", "message"),
    [
        (_files(vm_available_bytes=2259), 100_000, "VM /data"),
        (_files(vm_available_bytes=100_000), 2259, "host APFS"),
    ],
)
def test_either_side_insufficient_rejects_at_required_minus_one(
    files: VolumeFileState, host: int, message: str
) -> None:
    target = read_volume_target("http://m", "bucket", 7, fetch=lambda _: _status(_volume()))
    with pytest.raises(VacuumError, match=message):
        build_preflight(
            target_reader=lambda: target,
            file_reader=lambda: files,
            host_available_reader=lambda: host,
            inflight_growth_allowance_bytes=220,
            safety_reserve_bytes=1000,
        )


def test_existing_vacuum_state_rejects_before_host_read() -> None:
    host_calls = []
    target = read_volume_target("http://m", "bucket", 7, fetch=lambda _: _status(_volume()))
    with pytest.raises(VacuumError, match="temporary state"):
        build_preflight(
            target_reader=lambda: target,
            file_reader=lambda: _files(temporary_files=(".cpd",)),
            host_available_reader=lambda: host_calls.append(1) or 100_000,
            inflight_growth_allowance_bytes=0,
            safety_reserve_bytes=1,
        )
    assert host_calls == []


def test_vm_available_exactly_equal_to_required_free_is_accepted() -> None:
    target = read_volume_target("http://m", "bucket", 7, fetch=lambda _: _status(_volume()))
    report = build_preflight(
        target_reader=lambda: target,
        file_reader=lambda: _files(vm_available_bytes=2260),
        host_available_reader=lambda: 100_000,
        inflight_growth_allowance_bytes=220,
        safety_reserve_bytes=1000,
    )
    assert report.required_free_bytes == 2260
    assert report.files.vm_available_bytes == 2260


@pytest.mark.parametrize("disk_type", [0, False, [], {}])
def test_falsey_non_string_disk_type_is_rejected(disk_type: object) -> None:
    status = _status(_volume() | {"DiskType": disk_type})
    with pytest.raises(VacuumError, match="disk type"):
        read_volume_target("http://m", "bucket", 7, fetch=lambda _: status)


@pytest.mark.parametrize("disk_type", [None, ""])
def test_none_and_empty_disk_type_use_protocol_default(disk_type: object) -> None:
    status = _status(_volume() | {"DiskType": disk_type})
    target = read_volume_target("http://m", "bucket", 7, fetch=lambda _: status)
    assert target.disk_type == "hdd"


def test_missing_disk_type_uses_protocol_default() -> None:
    volume = _volume()
    del volume["DiskType"]
    target = read_volume_target("http://m", "bucket", 7, fetch=lambda _: _status(volume))
    assert target.disk_type == "hdd"


@pytest.mark.parametrize(("growth", "reserve"), [(-1, 1), (0, 0), (0, -1)])
def test_budget_configuration_is_mandatory(growth: int, reserve: int) -> None:
    with pytest.raises(VacuumError):
        build_preflight(
            target_reader=lambda: pytest.fail("target must not be read"),
            file_reader=lambda: pytest.fail("files must not be read"),
            host_available_reader=lambda: pytest.fail("host must not be read"),
            inflight_growth_allowance_bytes=growth,
            safety_reserve_bytes=reserve,
        )


@pytest.mark.parametrize(
    "status",
    [
        {},
        {"Volumes": False},
        _status(_volume(size="1000")),
        _status(_volume(revision=True)),
        _status(_volume() | {"DiskId": -1}),
    ],
)
def test_malformed_master_evidence_is_rejected(status: dict) -> None:
    with pytest.raises(VacuumError):
        read_volume_target("http://m", "bucket", 7, fetch=lambda _: status)
