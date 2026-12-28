from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from server.app.agent_broker.claim import claim_in_transaction
from server.app.agent_broker.claim_batch import claim_batch
from server.app.configuration.storage_metrics import StorageMetricsConfig
from server.app.executors.leases import ExecutorLeaseRepository
from server.app.storage.host_metrics import HostStorageSample, write_host_sample
from server.app.storage.storage_backpressure import (
    HostStorageBackpressure,
    StorageBackpressureError,
    get_storage_backpressure,
)

pytestmark = pytest.mark.no_db
_NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
_LOCAL_ENV = {
    "AGENT_LEGION_S3_BUCKET": "bucket",
    "AGENT_LEGION_S3_ENDPOINT": "http://seaweedfs:8333",
}


def _config(tmp_path: Path, *, thresholds: tuple[int, int, int] | None = (100, 50, 150)):
    warning, hard, resume = thresholds or (None, None, None)
    return StorageMetricsConfig(
        sample_file=tmp_path / "sample.json",
        stale_after_seconds=30,
        warning_available_bytes=warning,
        hard_available_bytes=hard,
        resume_available_bytes=resume,
    )


def _guard(
    tmp_path: Path,
    *,
    config: StorageMetricsConfig | None = None,
    env: dict[str, str] | None = None,
) -> HostStorageBackpressure:
    return HostStorageBackpressure(
        config or _config(tmp_path), env=env or _LOCAL_ENV, now=lambda: _NOW
    )


def _sample(
    tmp_path: Path,
    available: int | None,
    *,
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


def test_default_configuration_does_not_gate_or_read_a_sample(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "server.app.storage.storage_backpressure.read_host_storage",
        lambda *_args, **_kwargs: pytest.fail("disabled guard must not read host samples"),
    )
    guard = _guard(tmp_path, config=_config(tmp_path, thresholds=None))
    assert guard.new_work_allowed()
    _sample(tmp_path, 0)
    assert guard.new_work_allowed()


def test_low_host_blocks_without_consulting_container_df(tmp_path: Path) -> None:
    _sample(tmp_path, 50)
    guard = _guard(tmp_path)
    with pytest.raises(StorageBackpressureError, match="storage_backpressure") as caught:
        guard.require_new_work()
    assert caught.value.state == "hard"
    assert caught.value.retry_after_seconds == 30


@pytest.mark.parametrize("kind", ["missing", "stale", "future", "down", "nan", "inf", "malformed"])
def test_enabled_guard_fails_closed_for_unusable_host_samples(tmp_path: Path, kind: str) -> None:
    if kind == "stale":
        _sample(tmp_path, 500, age=30)
    elif kind == "future":
        _sample(tmp_path, 500, age=-0.001)
    elif kind == "down":
        _sample(tmp_path, None, up=False)
    elif kind in {"nan", "inf", "malformed"}:
        value: dict[str, Any] = HostStorageSample(
            "docker_desktop", True, _NOW, 500, 2048, 4096
        ).to_dict()
        if kind == "nan":
            value["host_filesystem_available_bytes"] = float("nan")
        elif kind == "inf":
            value["host_filesystem_available_bytes"] = float("inf")
        else:
            value["host_filesystem_available_bytes"] = "500"
        (tmp_path / "sample.json").write_text(json.dumps(value))
    assert not _guard(tmp_path).new_work_allowed(), kind


@pytest.mark.parametrize("mode", ["external", "off", "unsupported"])
def test_non_applicable_storage_does_not_inherit_host_gate(tmp_path: Path, mode: str) -> None:
    env = dict(_LOCAL_ENV)
    config = _config(tmp_path)
    if mode == "external":
        env["AGENT_LEGION_S3_ENDPOINT"] = "https://objects.example.com"
        _sample(tmp_path, 0)
    elif mode == "off":
        config = StorageMetricsConfig(
            sample_file=config.sample_file,
            host_profile="off",
            stale_after_seconds=30,
            warning_available_bytes=100,
            hard_available_bytes=50,
            resume_available_bytes=150,
        )
    else:
        _sample(tmp_path, None, up=False, profile="unsupported")
    assert _guard(tmp_path, config=config, env=env).new_work_allowed()


@pytest.mark.parametrize("phase", ["healthy", "stale", "down", "future"])
def test_unsupported_identity_change_fails_closed_after_valid_sample(
    tmp_path: Path, phase: str
) -> None:
    guard = _guard(tmp_path)
    if phase == "healthy":
        _sample(tmp_path, 50)
    elif phase == "stale":
        _sample(tmp_path, 50, age=30)
    elif phase == "down":
        _sample(tmp_path, None, up=False)
    else:
        _sample(tmp_path, 500, age=-1)
    assert not guard.new_work_allowed()
    _sample(tmp_path, None, up=False, profile="unsupported")
    decision = guard.evaluate()
    assert decision.identity_degraded
    assert not guard.new_work_allowed()
    _sample(tmp_path, 149)
    assert not guard.new_work_allowed()
    _sample(tmp_path, 150)
    assert guard.new_work_allowed()


@pytest.mark.parametrize(
    "metric",
    [
        "host_filesystem_available_bytes",
        "docker_disk_image_allocated_bytes",
        "docker_disk_image_logical_bytes",
    ],
)
def test_incomplete_metric_identity_stays_armed_until_resume(tmp_path: Path, metric: str) -> None:
    value = HostStorageSample("docker_desktop", True, _NOW, 50, 2048, 4096).to_dict()
    value[metric] = None
    (tmp_path / "sample.json").write_text(json.dumps(value))
    guard = _guard(tmp_path)
    assert not guard.new_work_allowed()
    _sample(tmp_path, None, up=False, profile="unsupported")
    assert not guard.new_work_allowed()
    _sample(tmp_path, 149)
    assert not guard.new_work_allowed()
    _sample(tmp_path, 150)
    assert guard.new_work_allowed()


def test_recovery_requires_resume_and_tolerates_warning_band_jitter(tmp_path: Path) -> None:
    guard = _guard(tmp_path)
    for available, allowed in [
        (51, True),
        (50, False),
        (149, False),
        (150, True),
        (100, True),
        (101, True),
        (50, False),
        (150, True),
    ]:
        _sample(tmp_path, available)
        assert guard.new_work_allowed() is allowed, available


def test_host_registry_shares_one_guard_per_data_dir(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AGENT_LEGION_STORAGE_WARNING_AVAILABLE_BYTES", "100")
    monkeypatch.setenv("AGENT_LEGION_STORAGE_HARD_AVAILABLE_BYTES", "50")
    monkeypatch.setenv("AGENT_LEGION_STORAGE_RESUME_AVAILABLE_BYTES", "150")
    assert get_storage_backpressure(tmp_path) is get_storage_backpressure(tmp_path)


def test_local_lease_and_both_remote_claim_apis_stop_before_db(tmp_path: Path, monkeypatch) -> None:
    _sample(tmp_path, 50)
    guard = _guard(tmp_path)
    monkeypatch.setattr("server.app.executors.leases.init_db", lambda _: None)
    monkeypatch.setattr(
        "server.app.executors._lease_write_paths.try_claim",
        lambda *_: pytest.fail("local DB claim must not run"),
    )
    monkeypatch.setattr(
        "server.app.executors._lease_write_paths.try_claim_many",
        lambda *_: pytest.fail("local DB batch claim must not run"),
    )
    repo = ExecutorLeaseRepository(
        "postgresql://unused", data_dir=tmp_path, storage_backpressure=guard
    )
    assert repo.try_claim(None) is None  # type: ignore[arg-type]
    assert repo.try_claim_many([None, None]) == [None, None]  # type: ignore[list-item]

    monkeypatch.setenv("AGENT_LEGION_STORAGE_WARNING_AVAILABLE_BYTES", "100")
    monkeypatch.setenv("AGENT_LEGION_STORAGE_HARD_AVAILABLE_BYTES", "50")
    monkeypatch.setenv("AGENT_LEGION_STORAGE_RESUME_AVAILABLE_BYTES", "150")
    monkeypatch.setenv("AGENT_LEGION_S3_BUCKET", "bucket")
    monkeypatch.setenv("AGENT_LEGION_S3_ENDPOINT", "http://seaweedfs:8333")
    broker = SimpleNamespace(data_dir=tmp_path)
    with pytest.raises(StorageBackpressureError):
        claim_in_transaction(broker, None, "worker")  # type: ignore[arg-type]
    with pytest.raises(StorageBackpressureError):
        claim_batch(broker, "worker", None, None, limit=2)  # type: ignore[arg-type]


def test_concurrent_remote_and_local_claims_share_fail_closed_guard(
    tmp_path: Path, monkeypatch
) -> None:
    _sample(tmp_path, 50)
    for name, value in {
        "AGENT_LEGION_STORAGE_WARNING_AVAILABLE_BYTES": "100",
        "AGENT_LEGION_STORAGE_HARD_AVAILABLE_BYTES": "50",
        "AGENT_LEGION_STORAGE_RESUME_AVAILABLE_BYTES": "150",
        **_LOCAL_ENV,
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("server.app.executors.leases.init_db", lambda _: None)
    monkeypatch.setattr(
        "server.app.executors._lease_write_paths.try_claim",
        lambda *_: pytest.fail("local DB claim must not run"),
    )
    monkeypatch.setattr(
        "server.app.agent_broker.claim_batch.claim_batch_with_retry",
        lambda *_args, **_kwargs: pytest.fail("remote DB claim must not run"),
    )
    repo = ExecutorLeaseRepository("postgresql://unused", data_dir=tmp_path)
    broker = SimpleNamespace(data_dir=tmp_path)
    assert repo._storage_backpressure is get_storage_backpressure(tmp_path)

    def claim(index: int) -> bool:
        if index % 2:
            return repo.try_claim(None) is not None  # type: ignore[arg-type]
        try:
            claim_batch(broker, "worker", None, None, limit=1)  # type: ignore[arg-type]
        except StorageBackpressureError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(claim, range(32))) == [False] * 32
