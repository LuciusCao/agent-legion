"""Local spool-byte accounting and claim-capacity backpressure (#1695)."""

from __future__ import annotations

import json
import threading
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.workers.upload_queue_testlib import QueueFakeClient, _execution_dir, _queue, _task
from worker.claim_budget import pass_budget
from worker.upload import spool
from worker.upload.queue import PENDING_FILENAME

pytestmark = pytest.mark.no_db


def test_restore_rebuilds_retained_bytes_before_claim(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    for execution_id in ("exec-1", "exec-2"):
        execution_dir = _execution_dir(work_root, execution_id)
        (execution_dir / "job" / "output.json").write_bytes(b"x" * 17)
        task = _task(work_root, execution_id=execution_id)
        (execution_dir / PENDING_FILENAME).write_text(json.dumps(task.to_json()), encoding="utf-8")
    stop = threading.Event()
    stop.set()
    queue = _queue(QueueFakeClient(), stop=stop)

    assert queue.restore(work_root) == 2
    queue.shutdown()

    assert queue.spool_bytes == 34
    assert queue.spool_backpressure(work_root, max_bytes=34, min_free_bytes=0) is True
    assert queue.spool_backpressure(work_root, max_bytes=35, min_free_bytes=0) is False


def test_missing_work_root_rebuild_is_empty_not_unavailable(tmp_path: Path) -> None:
    queue = _queue(QueueFakeClient())

    queue._spool.rebuild(tmp_path / "missing-work-root")

    assert queue.spool_bytes == 0
    assert queue.spool_backpressure(tmp_path, max_bytes=1, min_free_bytes=0) is False


def test_delivery_releases_accounted_bytes(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "output.json").write_bytes(b"x" * 17)
    queue = _queue(QueueFakeClient())
    queue.submit(_task(work_root))
    assert queue.spool_bytes == 17

    queue.shutdown()

    assert queue.spool_bytes == 0
    assert queue.spool_backpressure(work_root, max_bytes=1, min_free_bytes=0) is False


@pytest.mark.parametrize("error_type", [PermissionError, OSError], ids=["permission", "oserror"])
def test_unreadable_output_preserves_live_account_and_backpressure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[OSError],
    capsys: pytest.CaptureFixture[str],
) -> None:
    work_root = tmp_path / "work"
    output = _execution_dir(work_root) / "job" / "output.json"
    output.write_bytes(b"x" * 17)
    queue = _queue(QueueFakeClient())
    task = _task(work_root)
    (work_root / "exec-1" / PENDING_FILENAME).write_text(json.dumps(task.to_json()))
    queue._spool.update(task)
    assert queue.spool_bytes == 17
    original = Path.stat

    def denied(path: Path, *args: Any, **kwargs: Any):
        if path == output:
            raise error_type("sensitive-local-path")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", denied)
    queue._spool.update(task)

    assert original(output).st_size == 17
    assert queue.spool_bytes == 17
    assert queue.spool_backpressure(work_root, max_bytes=1, min_free_bytes=0) is True
    assert "sensitive-local-path" not in capsys.readouterr().out
    monkeypatch.undo()
    output.unlink()
    queue._spool.update(task)
    assert queue.spool_bytes == 0
    assert queue.spool_backpressure(work_root, max_bytes=1, min_free_bytes=0) is False


@pytest.mark.parametrize("error_type", [PermissionError, OSError], ids=["permission", "oserror"])
def test_rebuild_unreadable_output_is_conservative_and_missing_file_releases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_type: type[OSError]
) -> None:
    work_root = tmp_path / "work"
    output = _execution_dir(work_root) / "job" / "output.json"
    output.write_bytes(b"x" * 17)
    queue = _queue(QueueFakeClient())
    task = _task(work_root)
    (work_root / "exec-1" / PENDING_FILENAME).write_text(json.dumps(task.to_json()))
    queue._spool.update(task)
    assert queue.spool_bytes == 17
    original = Path.stat

    def denied(path: Path, *args: Any, **kwargs: Any):
        if path == output:
            raise error_type("sensitive-local-path")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", denied)
    queue._spool.rebuild(work_root)

    assert original(output).st_size == 17
    assert queue.spool_bytes == 17
    assert queue.spool_backpressure(work_root, max_bytes=1, min_free_bytes=0) is True
    fresh_queue = _queue(QueueFakeClient())
    fresh_queue._spool.rebuild(work_root)
    assert fresh_queue.spool_backpressure(work_root, max_bytes=1, min_free_bytes=0) is True
    monkeypatch.undo()
    output.unlink()
    queue._spool.rebuild(work_root)
    assert queue.spool_bytes == 0
    assert queue.spool_backpressure(work_root, max_bytes=1, min_free_bytes=0) is False


def test_spool_accounting_finishes_before_handoff_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_root = tmp_path / "work"
    _execution_dir(work_root)
    queue = _queue(QueueFakeClient())
    task = _task(work_root)
    release_flags: list[bool] = []
    original = queue._spool.update

    def observe(task) -> None:
        release_flags.append(task.delivery_done.is_set())
        original(task)

    monkeypatch.setattr(queue._spool, "update", observe)
    queue.submit(task)
    queue.shutdown()

    assert release_flags
    assert set(release_flags) == {False}


def test_low_disk_watermark_pauses_claims_without_stopping_uploads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_root = tmp_path / "work"
    work_root.mkdir()
    queue = _queue(QueueFakeClient())
    monkeypatch.setattr(spool.shutil, "disk_usage", lambda path: SimpleNamespace(free=63))

    assert queue.spool_backpressure(work_root, max_bytes=1024, min_free_bytes=64) is True
    assert queue.depth == 0
    monkeypatch.setattr(spool.shutil, "disk_usage", lambda path: SimpleNamespace(free=65))
    assert queue.spool_backpressure(work_root, max_bytes=1024, min_free_bytes=64) is False
    monkeypatch.setattr(spool.shutil, "disk_usage", lambda path: SimpleNamespace(free=0))
    assert queue.spool_backpressure(work_root, max_bytes=1024, min_free_bytes=0) is False


def test_spool_backpressure_zeroes_budget_and_declared_capacity() -> None:
    agent: Future[None] = Future()
    code: Future[None] = Future()
    active = {agent, code}
    kinds = {agent: "agent", code: "code"}

    budget, declared = pass_budget(
        active,
        kinds,
        effective=4,
        targets=(4, 3),
        claim_enabled=True,
        pool_deferred=set(),
        upload_depth=0,
        backlog=None,
        artifact_spool_blocked=True,
    )

    assert budget == {"agent": 0, "code": 0}
    assert declared == {"agent": 1, "code": 1}


def test_spool_defaults_are_bounded_and_console_editable(tmp_path: Path) -> None:
    from worker.config_store import WorkerConfigStore
    from worker.transfer_controls import load_transfer_controls

    store = WorkerConfigStore(tmp_path)
    config = store.read(require_identity=False)
    assert config["artifact_spool_max_bytes"] == 4 * 64 * 1024 * 1024
    assert config["artifact_spool_min_free_bytes"] == 64 * 1024 * 1024
    updated = store.update_public(
        {
            "host_url": "http://127.0.0.1:8000",
            "worker_id": "worker-1",
            "artifact_spool_max_bytes": 1024,
            "artifact_spool_min_free_bytes": 512,
        }
    )
    assert updated["artifact_spool_max_bytes"] == 1024
    controls = load_transfer_controls(store.path)
    assert controls.artifact_spool_max_bytes == 1024
    assert controls.artifact_spool_min_free_bytes == 512
