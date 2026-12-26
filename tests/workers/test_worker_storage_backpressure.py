from __future__ import annotations

import json
import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from server.app.storage.host_metrics import HostStorageSample, read_host_sample, write_host_sample
from worker.claim_batch import ClaimRunContext, drain_budget
from worker.cleanup import clean_work_root
from worker.host.storage import HostStorageConfig, HostStorageGuard
from worker.spool_controls import pass_budget_with_spool
from worker.stale_sweep import sweep_stale_executions
from worker.transfer_controls import TransferControls, load_transfer_controls

pytestmark = pytest.mark.no_db
_NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def _config(tmp_path: Path) -> HostStorageConfig:
    return HostStorageConfig(
        sample_file=tmp_path / "sample.json",
        stale_after_seconds=30,
        warning_available_bytes=100,
        hard_available_bytes=50,
        resume_available_bytes=150,
    )


def _sample(
    tmp_path: Path,
    available: int | None,
    *,
    age: float = 0,
    up: bool = True,
    profile: str = "docker_desktop",
    now: datetime = _NOW,
) -> None:
    value = {
        "schema_version": 1,
        "profile": profile,
        "collector_up": up,
        "sampled_at": (now - timedelta(seconds=age)).isoformat().replace("+00:00", "Z"),
        "host_filesystem_available_bytes": available if up else None,
        "docker_disk_image_allocated_bytes": 2048 if up else None,
        "docker_disk_image_logical_bytes": 4096 if up else None,
    }
    (tmp_path / "sample.json").write_text(json.dumps(value))


def test_worker_default_does_not_read_host_sample(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "worker.host.storage._read_sample",
        lambda _: pytest.fail("disabled guard must not read host samples"),
    )
    config = HostStorageConfig(sample_file=tmp_path / "missing.json")
    assert not HostStorageGuard(config, now=lambda: _NOW).blocked()


@pytest.mark.parametrize("available", [50, 0])
def test_worker_hard_threshold_equality_blocks(tmp_path: Path, available: int) -> None:
    _sample(tmp_path, available)
    assert HostStorageGuard(_config(tmp_path), now=lambda: _NOW).blocked()


@pytest.mark.parametrize("available", [51, 100, 101, 150])
def test_worker_warning_and_normal_watermarks_allow_new_work(
    tmp_path: Path, available: int
) -> None:
    _sample(tmp_path, available)
    assert not HostStorageGuard(_config(tmp_path), now=lambda: _NOW).blocked()


def test_worker_resume_hysteresis_survives_stale_interval(tmp_path: Path) -> None:
    guard = HostStorageGuard(_config(tmp_path), now=lambda: _NOW)
    _sample(tmp_path, 50)
    assert guard.blocked()
    _sample(tmp_path, 149)
    assert guard.blocked()
    _sample(tmp_path, 500, age=30)
    assert guard.blocked()
    _sample(tmp_path, 149)
    assert guard.blocked()
    _sample(tmp_path, 150)
    assert not guard.blocked()
    _sample(tmp_path, 100)
    assert not guard.blocked()


def test_worker_resume_may_equal_warning(tmp_path: Path) -> None:
    config = HostStorageConfig(
        sample_file=tmp_path / "sample.json",
        stale_after_seconds=30,
        warning_available_bytes=100,
        hard_available_bytes=50,
        resume_available_bytes=100,
    )
    guard = HostStorageGuard(config, now=lambda: _NOW)
    _sample(tmp_path, 50)
    assert guard.blocked()
    _sample(tmp_path, 99)
    assert guard.blocked()
    _sample(tmp_path, 100)
    assert not guard.blocked()


@pytest.mark.parametrize("kind", ["missing", "stale", "future", "nan", "inf", "down"])
def test_worker_enabled_guard_fails_closed(tmp_path: Path, kind: str) -> None:
    if kind == "stale":
        _sample(tmp_path, 500, age=30)
    elif kind == "future":
        _sample(tmp_path, 500, age=-1)
    elif kind == "down":
        _sample(tmp_path, None, up=False)
    elif kind in {"nan", "inf"}:
        _sample(tmp_path, 500)
        value = json.loads((tmp_path / "sample.json").read_text())
        value["host_filesystem_available_bytes"] = float("nan") if kind == "nan" else float("inf")
        (tmp_path / "sample.json").write_text(json.dumps(value))
    assert HostStorageGuard(_config(tmp_path), now=lambda: _NOW).blocked(), kind


def test_worker_unsupported_profile_does_not_fabricate_host_gate(tmp_path: Path) -> None:
    _sample(tmp_path, None, up=False, profile="unsupported")
    assert not HostStorageGuard(_config(tmp_path), now=lambda: _NOW).blocked()


@pytest.mark.parametrize("cleanup_kind", ["startup", "stale"])
def test_cleanup_preserves_host_metrics_and_prunes_execution_dirs(
    tmp_path: Path, cleanup_kind: str
) -> None:
    work_root = tmp_path / "work"
    sample_path = work_root / "host-metrics" / "sample.json"
    sample = HostStorageSample("docker_desktop", True, _NOW, 100, 2048, 4096)
    write_host_sample(sample_path, sample)
    execution_dir = work_root / "execution-old"
    execution_dir.mkdir(parents=True)
    (execution_dir / "events.jsonl").write_text("old")

    if cleanup_kind == "startup":
        clean_work_root(work_root)
    else:
        for path in [work_root, *work_root.rglob("*")]:
            os.utime(path, (0, 0), follow_symlinks=False)
        sweep_stale_executions(work_root, max_age_seconds=0, now=1_000_000)

    assert sample_path.parent.is_dir()
    assert read_host_sample(sample_path) == sample
    assert not execution_dir.exists()


def test_host_metrics_atomic_writes_survive_cleanup_races(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    sample_path = work_root / "host-metrics" / "sample.json"
    write_host_sample(sample_path, HostStorageSample("docker_desktop", True, _NOW, 0, 1, 2))

    for available in range(1, 11):
        sample = HostStorageSample("docker_desktop", True, _NOW, available, 2048, 4096)
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [
                pool.submit(clean_work_root, work_root),
                pool.submit(sweep_stale_executions, work_root, 0, now=time.time() + 100),
                pool.submit(write_host_sample, sample_path, sample),
            ]
            for future in futures:
                future.result()
        assert sample_path.parent.is_dir()
        assert read_host_sample(sample_path) == sample


@pytest.mark.parametrize("phase", ["healthy", "stale", "down", "future"])
def test_worker_unsupported_identity_change_fails_closed_after_valid_sample(
    tmp_path: Path, phase: str
) -> None:
    guard = HostStorageGuard(_config(tmp_path), now=lambda: _NOW)
    if phase == "healthy":
        _sample(tmp_path, 50)
    elif phase == "stale":
        _sample(tmp_path, 50, age=30)
    elif phase == "down":
        _sample(tmp_path, None, up=False)
    else:
        _sample(tmp_path, 500, age=-1)
    assert guard.blocked()
    _sample(tmp_path, None, up=False, profile="unsupported")
    assert guard.blocked()
    _sample(tmp_path, 149)
    assert guard.blocked()
    _sample(tmp_path, 150)
    assert not guard.blocked()


@pytest.mark.parametrize(
    "metric",
    [
        "host_filesystem_available_bytes",
        "docker_disk_image_allocated_bytes",
        "docker_disk_image_logical_bytes",
    ],
)
def test_worker_incomplete_metric_identity_stays_armed_until_resume(
    tmp_path: Path, metric: str
) -> None:
    value = HostStorageSample("docker_desktop", True, _NOW, 50, 2048, 4096).to_dict()
    value[metric] = None
    (tmp_path / "sample.json").write_text(json.dumps(value))
    guard = HostStorageGuard(_config(tmp_path), now=lambda: _NOW)
    assert guard.blocked()
    _sample(tmp_path, None, up=False, profile="unsupported")
    assert guard.blocked()
    _sample(tmp_path, 149)
    assert guard.blocked()
    _sample(tmp_path, 150)
    assert not guard.blocked()


class _Uploads:
    def __init__(self) -> None:
        self.depth = 2
        self.calls = 0

    def spool_backpressure(self, work_root: Path, *, max_bytes: int, min_free_bytes: int) -> bool:
        assert work_root.is_dir()
        assert max_bytes > 0
        assert min_free_bytes == 0
        self.calls += 1
        return False


def test_host_low_zeroes_claim_despite_container_spool_df_headroom(tmp_path: Path) -> None:
    config = _config(tmp_path)
    uploads = _Uploads()
    transfer = TransferControls(
        artifact_spool_max_bytes=1024,
        artifact_spool_min_free_bytes=0,
        host_storage=config,
    )
    agent: Future[None] = Future()
    code: Future[None] = Future()
    active = {agent, code}
    kinds = {agent: "agent", code: "code"}
    deferred: set[str] = set()

    def budget():
        return pass_budget_with_spool(
            active,
            kinds,
            spool=(uploads, tmp_path, transfer),
            effective=4,
            targets=(4, 3),
            claim_enabled=True,
            pool_deferred=deferred,
        )

    _sample(tmp_path, 50, now=datetime.now(UTC))
    assert budget() == ({"agent": 0, "code": 0}, {"agent": 1, "code": 1})
    _sample(tmp_path, 149, now=datetime.now(UTC))
    assert budget()[0] == {"agent": 0, "code": 0}
    _sample(tmp_path, 150, now=datetime.now(UTC))
    assert budget() == ({"agent": 3, "code": 2}, {"agent": 4, "code": 3})
    assert uploads.calls == 3
    assert uploads.depth == 2
    assert active == {agent, code}


def test_zero_host_budget_never_enters_claim_request(tmp_path: Path) -> None:
    client = SimpleNamespace(claim_batch=Mock())
    ctx = ClaimRunContext(
        client=client,
        worker_id="worker",
        pool=None,
        run_args=(),
        run_tail=(),
        heartbeat_registry=None,
        active=set(),
        active_kinds={},
        pool_deferred=set(),
        stop=threading.Event(),
    )
    claimed, rtt = drain_budget(
        ctx,
        {"agent": 0, "code": 0},
        {"agent": 1, "code": 1},
        32,
        2,
        True,
    )
    assert (claimed, rtt) == (False, 0.0)
    client.claim_batch.assert_not_called()


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "0", "-1"])
def test_worker_host_config_rejects_non_finite_or_non_positive_stale_timeout(
    tmp_path: Path, monkeypatch, value: str
) -> None:
    path = tmp_path / "worker.json"
    path.write_text(json.dumps({"work_root": str(tmp_path / "work")}))
    monkeypatch.setenv("AGENT_LEGION_STORAGE_SAMPLE_STALE_AFTER_SECONDS", value)
    with pytest.raises(ValueError, match="finite positive"):
        load_transfer_controls(path)


def test_worker_host_config_uses_work_root_sample_and_host_thresholds(
    tmp_path: Path, monkeypatch
) -> None:
    path = tmp_path / "worker.json"
    path.write_text(json.dumps({"work_root": str(tmp_path / "work")}))
    monkeypatch.setenv("AGENT_LEGION_STORAGE_WARNING_AVAILABLE_BYTES", "100")
    monkeypatch.setenv("AGENT_LEGION_STORAGE_HARD_AVAILABLE_BYTES", "50")
    monkeypatch.setenv("AGENT_LEGION_STORAGE_RESUME_AVAILABLE_BYTES", "150")
    monkeypatch.delenv("AGENT_LEGION_HOST_STORAGE_SAMPLE_FILE", raising=False)
    controls = load_transfer_controls(path)
    assert controls.host_storage is not None
    assert controls.host_storage.sample_file == tmp_path / "work" / "host-metrics" / "sample.json"
    assert controls.host_storage.hard_available_bytes == 50
    assert controls.host_storage.resume_available_bytes == 150
