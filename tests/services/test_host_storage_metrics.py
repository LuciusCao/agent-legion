from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.remote.host_storage_metrics import main
from server.app.storage.host_metrics import (
    HostSampleError,
    HostStorageSample,
    collect_host_sample,
    read_host_sample,
    write_host_sample,
)

pytestmark = pytest.mark.no_db
_NOW = datetime(2026, 12, 26, tzinfo=UTC)


def test_collects_physical_blocks_and_host_available_bytes() -> None:
    metadata = SimpleNamespace(st_mode=stat.S_IFREG, st_blocks=7, st_size=4096)
    sample = collect_host_sample(
        disk_image=Path("/private/host/Docker.raw"),
        platform_system="darwin",
        now=_NOW,
        lstat_fn=lambda _: metadata,
        statvfs_fn=lambda _: SimpleNamespace(f_bavail=11, f_frsize=512),
    )
    assert sample.collector_up
    assert sample.host_filesystem_available_bytes == 5632
    assert sample.docker_disk_image_allocated_bytes == 3584
    assert sample.docker_disk_image_logical_bytes == 4096
    assert "/private/host" not in json.dumps(sample.to_dict())


def test_non_docker_desktop_does_not_probe_or_fabricate_metrics() -> None:
    def fail(_):
        raise AssertionError("must not probe")

    sample = collect_host_sample(
        disk_image=Path("/ordinary/linux/Docker.raw"),
        platform_system="linux",
        now=_NOW,
        lstat_fn=fail,
        statvfs_fn=fail,
    )
    assert sample.profile == "unsupported"
    assert not sample.collector_up
    assert sample.host_filesystem_available_bytes is None


def test_real_file_collection_uses_st_blocks(tmp_path: Path) -> None:
    image = tmp_path / "Docker.raw"
    image.write_bytes(b"test")
    sample = collect_host_sample(disk_image=image, platform_system="darwin", now=_NOW)
    metadata = os.lstat(image)
    assert sample.collector_up
    assert sample.docker_disk_image_allocated_bytes == metadata.st_blocks * 512
    assert sample.docker_disk_image_logical_bytes == metadata.st_size


def test_sample_round_trip_is_atomic_and_sanitized(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "sample.json"
    sample = HostStorageSample("docker_desktop", True, _NOW, 100, 200, 300)
    write_host_sample(path, sample)
    assert read_host_sample(path) == sample
    assert path.stat().st_mode & 0o777 == 0o600
    assert list(path.parent.iterdir()) == [path]
    assert str(tmp_path) not in path.read_text()


def test_sample_reader_preserves_identity_with_incomplete_metrics(tmp_path: Path) -> None:
    value = HostStorageSample("docker_desktop", True, _NOW, 100, 200, 300).to_dict()
    value["docker_disk_image_allocated_bytes"] = None
    path = tmp_path / "sample.json"
    path.write_text(json.dumps(value))

    sample = read_host_sample(path)

    assert sample.profile == "docker_desktop"
    assert sample.host_filesystem_available_bytes == 100
    assert sample.docker_disk_image_allocated_bytes is None
    assert not sample.metrics_complete
    round_trip = tmp_path / "round-trip.json"
    write_host_sample(round_trip, sample)
    assert read_host_sample(round_trip) == sample


@pytest.mark.parametrize(
    "patch",
    [
        {"host_path": "/secret/home/Docker.raw"},
        {"collector_up": False},
        {"sampled_at": "not-a-time"},
        {"docker_disk_image_allocated_bytes": True},
    ],
)
def test_sample_reader_rejects_malformed_or_partial_samples(
    tmp_path: Path, patch: dict[str, object]
) -> None:
    value = HostStorageSample("docker_desktop", True, _NOW, 100, 200, 300).to_dict()
    value.update(patch)
    path = tmp_path / "sample.json"
    path.write_text(json.dumps(value))
    with pytest.raises(HostSampleError):
        read_host_sample(path)


@pytest.mark.parametrize(
    "patch",
    [
        {"profile": []},
        {"profile": {}},
        {"sampled_at": "0001-01-01T00:00:00+14:00"},
        {"sampled_at": "9999-12-31T23:59:59-12:00"},
    ],
)
def test_from_dict_normalizes_schema_and_timestamp_failures(patch: dict[str, object]) -> None:
    value = HostStorageSample("docker_desktop", True, _NOW, 100, 200, 300).to_dict()
    value.update(patch)
    with pytest.raises(HostSampleError):
        HostStorageSample.from_dict(value)


def test_failed_sample_cannot_carry_last_values_as_current(tmp_path: Path) -> None:
    value = HostStorageSample("docker_desktop", False, _NOW).to_dict()
    value["host_filesystem_available_bytes"] = 100
    path = tmp_path / "sample.json"
    path.write_text(json.dumps(value))
    with pytest.raises(HostSampleError):
        read_host_sample(path)


def test_reader_rejects_oversized_json_integer(tmp_path: Path) -> None:
    value = HostStorageSample("docker_desktop", True, _NOW, 100, 200, 300).to_dict()
    value["host_filesystem_available_bytes"] = "__large__"
    path = tmp_path / "sample.json"
    path.write_text(json.dumps(value).replace('"__large__"', "9" * 5000))
    assert path.stat().st_size < 16 * 1024
    with pytest.raises(HostSampleError):
        read_host_sample(path)


def test_reader_accepts_json_integer_within_python_limit(tmp_path: Path) -> None:
    value = HostStorageSample("docker_desktop", True, _NOW, 100, 200, 300).to_dict()
    value["host_filesystem_available_bytes"] = "__large__"
    path = tmp_path / "sample.json"
    digits = "9" * 1000
    path.write_text(json.dumps(value).replace('"__large__"', digits))
    sample = read_host_sample(path)
    assert sample.host_filesystem_available_bytes == int(digits)


def test_native_agent_once_writes_public_json(tmp_path: Path, monkeypatch, capsys) -> None:
    sample = HostStorageSample("docker_desktop", True, _NOW, 100, 200, 300)
    monkeypatch.setattr(
        "scripts.remote.host_storage_metrics.collect_host_sample", lambda **_: sample
    )
    output = tmp_path / "sample.json"
    assert main(["--once", "--output", str(output)]) == 0
    assert read_host_sample(output) == sample
    assert str(tmp_path) not in capsys.readouterr().out
