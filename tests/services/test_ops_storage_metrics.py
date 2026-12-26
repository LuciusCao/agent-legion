from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from server.app.configuration.storage_metrics import StorageMetricsConfig
from server.app.services.ops_metrics.storage import StorageMetricsService
from server.app.services.ops_metrics.storage_guard import StorageGuard
from server.app.storage.host_metrics import HostStorageSample, write_host_sample
from server.app.storage.storage_backpressure import HostStorageBackpressure

pytestmark = pytest.mark.no_db
_NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
_STATUS = {
    "Volumes": {
        "DataCenters": {
            "dc": {
                "rack": {
                    "node": [
                        {
                            "Id": 3,
                            "Collection": "bucket",
                            "Size": 2048,
                            "DeletedByteCount": 512,
                            "CompactRevision": 4,
                        }
                    ]
                }
            }
        }
    }
}


def _config(
    tmp_path: Path,
    *,
    profile: str = "auto",
    stale_after: float = 30,
    thresholds: tuple[int, int, int] | None = (100, 50, 150),
) -> StorageMetricsConfig:
    warning, hard, resume = thresholds or (None, None, None)
    return StorageMetricsConfig(
        sample_file=tmp_path / "sample.json",
        host_profile=profile,
        stale_after_seconds=stale_after,
        warning_available_bytes=warning,
        hard_available_bytes=hard,
        resume_available_bytes=resume,
    )


def _sample(
    tmp_path: Path,
    *,
    available: int | None = 100,
    age: float = 0,
    up: bool = True,
    profile: str = "docker_desktop",
) -> None:
    write_host_sample(
        tmp_path / "sample.json",
        HostStorageSample(
            profile=profile,
            collector_up=up,
            sampled_at=_NOW - timedelta(seconds=age),
            host_filesystem_available_bytes=available if up else None,
            docker_disk_image_allocated_bytes=2048 if up else None,
            docker_disk_image_logical_bytes=4096 if up else None,
        ),
    )


def _service(
    tmp_path: Path,
    *,
    config: StorageMetricsConfig | None = None,
    env: dict[str, str] | None = None,
    statvfs=None,
    fetch_json=None,
    cache_ttl_seconds: float = 0,
) -> StorageMetricsService:
    environment = {
        "AGENT_LEGION_S3_BUCKET": "bucket",
        "AGENT_LEGION_S3_ENDPOINT": "http://seaweedfs:8333",
        "AGENT_LEGION_HOST_RUNTIME": "docker",
        **(env or {}),
    }
    storage_config = config or _config(tmp_path)
    return StorageMetricsService(
        SimpleNamespace(data_dir=tmp_path / "container"),
        config=storage_config,
        env=environment,
        now=lambda: _NOW,
        statvfs=statvfs or (lambda _: SimpleNamespace(f_bavail=1024, f_frsize=1024)),
        fetch_json=fetch_json or (lambda _: _STATUS),
        cache_ttl_seconds=cache_ttl_seconds,
        backpressure=HostStorageBackpressure(storage_config, env=environment, now=lambda: _NOW),
    )


def test_host_low_container_high_exposes_both_and_hard_alert(tmp_path: Path) -> None:
    _sample(tmp_path, available=50)
    result = _service(tmp_path).snapshot()
    assert result["host_filesystem_available_bytes"] == 50
    assert result["container_filesystem_available_bytes"] == 1024 * 1024
    assert result["docker_disk_image_allocated_bytes"] == 2048
    assert result["storage_guard_state"] == "hard"
    assert result["alerts"] == [{"kind": "host_filesystem_low", "severity": "critical"}]
    assert result["collector_up"] is True
    assert result["seaweedfs_volumes"] == [
        {
            "volume_id": 3,
            "replica": 0,
            "size_bytes": 2048,
            "deleted_bytes": 512,
            "compact_revision": 4,
        }
    ]


@pytest.mark.parametrize("runtime", [None, "native"])
def test_native_host_does_not_mislabel_host_filesystem_as_container(
    tmp_path: Path, runtime: str | None
) -> None:
    _sample(tmp_path, available=50)
    env = {"AGENT_LEGION_HOST_RUNTIME": runtime or ""}
    result = _service(tmp_path, env=env).snapshot()

    assert result["host_filesystem_available_bytes"] == 50
    assert result["container_filesystem_available_bytes"] is None
    assert result["container_collector_up"] is None
    assert result["storage_guard_state"] == "hard"
    assert result["collector_up"] is True


def test_unconfigured_thresholds_observe_low_host_as_normal(tmp_path: Path) -> None:
    _sample(tmp_path, available=1)
    result = _service(tmp_path, config=_config(tmp_path, thresholds=None)).snapshot()
    assert result["storage_guard_state"] == "normal"
    assert result["alerts"] == []


@pytest.mark.parametrize(
    ("available", "expected"),
    [(50, "hard"), (51, "warning"), (99, "warning"), (100, "warning"), (101, "normal")],
)
def test_watermark_threshold_equalities(tmp_path: Path, available: int, expected: str) -> None:
    guard = StorageGuard(_config(tmp_path))
    decision = guard.classify(
        available_bytes=available,
        applicable=True,
        recognized=True,
        collector_up=True,
        stale=False,
    )
    assert decision.state == expected


def test_hard_resume_hysteresis_and_resume_warning_equality(tmp_path: Path) -> None:
    guard = StorageGuard(_config(tmp_path))

    def classify(available: int):
        return guard.classify(
            available_bytes=available,
            applicable=True,
            recognized=True,
            collector_up=True,
            stale=False,
        )

    assert classify(50).state == "hard"
    assert classify(149).state == "hard"
    resumed = classify(150)
    assert resumed.state == "normal"
    assert resumed.resumed

    equal = StorageGuard(_config(tmp_path, thresholds=(100, 50, 100)))
    assert (
        equal.classify(
            available_bytes=50, applicable=True, recognized=True, collector_up=True, stale=False
        ).state
        == "hard"
    )
    decision = equal.classify(
        available_bytes=100, applicable=True, recognized=True, collector_up=True, stale=False
    )
    assert decision.state == "warning"
    assert decision.resumed


@pytest.mark.parametrize(("age", "expected"), [(29.999, "warning"), (30, "stale")])
def test_sample_stale_equality(tmp_path: Path, age: float, expected: str) -> None:
    _sample(tmp_path, available=100, age=age)
    result = _service(tmp_path).snapshot()
    assert result["storage_guard_state"] == expected
    assert result["host_filesystem_available_bytes"] == 100
    assert result["sample_age_seconds"] == pytest.approx(age)
    if expected == "stale":
        assert result["host_collector_up"] is False
        assert result["collector_up"] is False
        assert result["alerts"] == [{"kind": "host_collector_stale", "severity": "warning"}]


def test_future_sample_is_not_accepted_as_fresh(tmp_path: Path) -> None:
    _sample(tmp_path, available=100, age=-1)
    result = _service(tmp_path).snapshot()
    assert result["sample_age_seconds"] == 0
    assert result["storage_guard_state"] == "stale"
    assert result["host_collector_up"] is False


def test_external_s3_ignores_local_docker_sample(tmp_path: Path) -> None:
    _sample(tmp_path, available=1)
    result = _service(
        tmp_path,
        env={"AGENT_LEGION_S3_ENDPOINT": "https://objects.example.com"},
    ).snapshot()
    assert result["deployment"] == "external_s3"
    assert result["storage_guard_state"] == "not_applicable"
    assert result["host_filesystem_available_bytes"] is None
    assert result["container_filesystem_available_bytes"] is None
    assert result["docker_disk_image_allocated_bytes"] is None
    assert result["seaweedfs_volumes"] is None
    assert result["collector_up"] is None
    assert result["alerts"] == []


def test_non_docker_sample_keeps_only_applicable_sources(tmp_path: Path) -> None:
    _sample(tmp_path, up=False, profile="unsupported")
    result = _service(tmp_path).snapshot()
    assert result["deployment"] == "seaweedfs"
    assert result["storage_guard_state"] == "not_applicable"
    assert result["host_metrics_applicable"] is False
    assert result["host_collector_up"] is None
    assert result["container_filesystem_available_bytes"] == 1024 * 1024
    assert result["collector_up"] is True


@pytest.mark.parametrize("phase", ["healthy", "stale", "down"])
def test_recognized_host_degradation_stays_unavailable_until_resume(
    tmp_path: Path, phase: str
) -> None:
    if phase == "healthy":
        _sample(tmp_path, available=50)
    elif phase == "stale":
        _sample(tmp_path, available=50, age=30)
    else:
        _sample(tmp_path, available=None, up=False)
    service = _service(tmp_path)
    initial = service.snapshot()
    assert initial["deployment"] == "docker_desktop"
    assert (
        initial["storage_guard_state"]
        == {
            "healthy": "hard",
            "stale": "stale",
            "down": "unavailable",
        }[phase]
    )

    _sample(tmp_path, available=None, up=False, profile="unsupported")
    degraded = service.snapshot()
    assert degraded["deployment"] == "docker_desktop"
    assert degraded["storage_guard_state"] == "unavailable"
    assert degraded["host_metrics_applicable"] is True
    assert degraded["collector_up"] is False
    assert degraded["host_collector_up"] is False
    assert degraded["alerts"] == [{"kind": "host_collector_unavailable", "severity": "warning"}]

    _sample(tmp_path, available=149)
    assert service.snapshot()["storage_guard_state"] == "hard"
    _sample(tmp_path, available=150)
    resumed = service.snapshot()
    assert resumed["storage_guard_state"] == "normal"
    assert resumed["collector_up"] is True
    assert resumed["alerts"] == []


@pytest.mark.parametrize(
    "metric",
    [
        "host_filesystem_available_bytes",
        "docker_disk_image_allocated_bytes",
        "docker_disk_image_logical_bytes",
    ],
)
def test_incomplete_metric_identity_stays_unavailable_until_resume(
    tmp_path: Path, metric: str
) -> None:
    value = HostStorageSample("docker_desktop", True, _NOW, 50, 2048, 4096).to_dict()
    value[metric] = None
    (tmp_path / "sample.json").write_text(json.dumps(value))
    service = _service(tmp_path)
    initial = service.snapshot()

    _sample(tmp_path, available=None, up=False, profile="unsupported")
    degraded = service.snapshot()
    assert degraded["deployment"] == "docker_desktop"
    assert degraded["storage_guard_state"] == "unavailable"
    assert degraded["host_metrics_applicable"] is True
    assert degraded["collector_up"] is False
    assert degraded["host_collector_up"] is False
    assert degraded["alerts"] == [{"kind": "host_collector_unavailable", "severity": "warning"}]

    _sample(tmp_path, available=149)
    assert service.snapshot()["storage_guard_state"] == "hard"
    _sample(tmp_path, available=150)
    resumed = service.snapshot()
    assert resumed["storage_guard_state"] == "normal"
    assert resumed["collector_up"] is True
    assert resumed["alerts"] == []
    assert initial["storage_guard_state"] == "unavailable"


def test_external_seaweed_collects_volumes_without_host_attribution(tmp_path: Path) -> None:
    _sample(tmp_path, available=1)
    result = _service(
        tmp_path,
        env={
            "AGENT_LEGION_S3_ENDPOINT": "https://objects.example.com",
            "AGENT_LEGION_SEAWEEDFS_MASTER_URL": "https://master.example.com:9333",
        },
    ).snapshot()
    assert result["deployment"] == "external_seaweedfs"
    assert result["host_filesystem_available_bytes"] is None
    assert result["container_filesystem_available_bytes"] is None
    assert result["seaweedfs_collector_up"] is True
    assert result["collector_up"] is True


def test_unrecognized_local_deployment_degrades_to_observation(tmp_path: Path) -> None:
    result = _service(tmp_path).snapshot()
    assert result["deployment"] == "unknown"
    assert result["storage_guard_state"] == "unknown"
    assert result["host_filesystem_available_bytes"] is None
    assert result["collector_up"] is False
    assert result["alerts"] == [{"kind": "host_deployment_unrecognized", "severity": "info"}]


def test_expected_docker_sample_missing_is_unavailable(tmp_path: Path) -> None:
    result = _service(tmp_path, config=_config(tmp_path, profile="docker-desktop")).snapshot()
    assert result["deployment"] == "docker_desktop"
    assert result["storage_guard_state"] == "unavailable"
    assert result["host_metrics_applicable"] is True
    assert result["alerts"] == [{"kind": "host_collector_unavailable", "severity": "warning"}]


@pytest.mark.parametrize("host_profile", ["auto", "docker-desktop"])
@pytest.mark.parametrize(
    "patch",
    [
        {"profile": []},
        {"profile": {}},
        {"sampled_at": "0001-01-01T00:00:00+14:00"},
        {"sampled_at": "9999-12-31T23:59:59-12:00"},
    ],
)
def test_malformed_host_sample_degrades_snapshot(
    tmp_path: Path, host_profile: str, patch: dict[str, object]
) -> None:
    value = HostStorageSample("docker_desktop", True, _NOW, 100, 200, 300).to_dict()
    value.update(patch)
    (tmp_path / "sample.json").write_text(json.dumps(value))

    result = _service(tmp_path, config=_config(tmp_path, profile=host_profile)).snapshot()

    expected_state = "unknown" if host_profile == "auto" else "unavailable"
    expected_alert = (
        "host_deployment_unrecognized" if host_profile == "auto" else "host_collector_unavailable"
    )
    assert result["storage_guard_state"] == expected_state
    assert result["host_filesystem_available_bytes"] is None
    assert result["docker_disk_image_allocated_bytes"] is None
    assert result["alerts"] == [
        {"kind": expected_alert, "severity": "info" if host_profile == "auto" else "warning"}
    ]


@pytest.mark.parametrize(
    "status",
    [
        {"Volumes": False},
        {"Volumes": []},
        {"Volumes": {"DataCenters": []}},
        {"Volumes": {"DataCenters": {"dc": []}}},
        {"Volumes": {"DataCenters": {"dc": {"rack": []}}}},
    ],
)
def test_malformed_seaweed_topology_degrades_snapshot(tmp_path: Path, status: dict) -> None:
    _sample(tmp_path, available=101)
    result = _service(tmp_path, fetch_json=lambda _: status).snapshot()

    assert result["seaweedfs_collector_up"] is False
    assert result["collector_up"] is False
    assert result["seaweedfs_volumes"] is None
    assert result["alerts"] == [{"kind": "seaweedfs_collector_unavailable", "severity": "warning"}]


@pytest.mark.parametrize("host_profile", ["auto", "docker-desktop"])
def test_oversized_json_integer_degrades_snapshot(tmp_path: Path, host_profile: str) -> None:
    value = HostStorageSample("docker_desktop", True, _NOW, 100, 200, 300).to_dict()
    value["host_filesystem_available_bytes"] = "__large__"
    (tmp_path / "sample.json").write_text(json.dumps(value).replace('"__large__"', "9" * 5000))

    result = _service(tmp_path, config=_config(tmp_path, profile=host_profile)).snapshot()

    expected_state = "unknown" if host_profile == "auto" else "unavailable"
    expected_alert = (
        "host_deployment_unrecognized" if host_profile == "auto" else "host_collector_unavailable"
    )
    assert result["storage_guard_state"] == expected_state
    assert result["host_filesystem_available_bytes"] is None
    assert result["docker_disk_image_allocated_bytes"] is None
    assert result["docker_disk_image_logical_bytes"] is None
    assert result["sample_age_seconds"] is None
    assert result["alerts"] == [
        {
            "kind": expected_alert,
            "severity": "info" if host_profile == "auto" else "warning",
        }
    ]


def test_all_reader_failures_degrade_without_sensitive_output(tmp_path: Path, caplog) -> None:
    _sample(tmp_path, up=False)

    def fail_statvfs(_):
        raise OSError(f"cannot read {tmp_path}/private")

    def fail_fetch(_):
        raise OSError("https://master.example.com/?X-Amz-Signature=secret-token")

    with caplog.at_level(logging.WARNING):
        result = _service(
            tmp_path,
            config=_config(tmp_path, profile="docker-desktop"),
            statvfs=fail_statvfs,
            fetch_json=fail_fetch,
        ).snapshot()
    assert result["storage_guard_state"] == "unavailable"
    assert result["container_collector_up"] is False
    assert result["seaweedfs_collector_up"] is False
    assert {alert["kind"] for alert in result["alerts"]} == {
        "host_collector_unavailable",
        "container_collector_unavailable",
        "seaweedfs_collector_unavailable",
    }
    public_text = json.dumps(result) + caplog.text
    assert str(tmp_path) not in public_text
    assert "X-Amz-Signature" not in public_text
    assert "secret-token" not in public_text


def test_snapshot_cache_bounds_master_reads(tmp_path: Path) -> None:
    _sample(tmp_path)
    calls = []

    def fetch(_):
        calls.append(1)
        return _STATUS

    service = _service(tmp_path, fetch_json=fetch, cache_ttl_seconds=30)
    assert service.snapshot() == service.snapshot()
    assert len(calls) == 1
