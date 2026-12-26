"""Lease loss during persistent artifact-spool refresh."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from tests.workers.upload_queue_testlib import QueueFakeClient, _execution_dir, _queue, _task
from worker.artifact.upload import DirectUploadUnavailable
from worker.execution.heartbeat_batch import BatchHeartbeatRegistry
from worker.execution.ownership import write_owner_marker
from worker.upload import queue as upload_queue
from worker.upload.queue import PENDING_FILENAME, UploadQueue

pytestmark = pytest.mark.no_db


class _MidBulkLostClient(QueueFakeClient):
    def __init__(self) -> None:
        super().__init__()
        self.upload_entered = threading.Event()
        self.release_upload = threading.Event()
        self.uploads_after_release = 0


def _wait_depth_zero(queue: UploadQueue, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() <= deadline:
        if queue.depth == 0:
            return True
        time.sleep(0.005)
    return False


def test_mid_bulk_condemnation_stops_spool_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lease lost while refreshing a spool stops before the next PUT."""
    monkeypatch.setattr(upload_queue, "_RETRY_BASE_SECONDS", 0.02)
    work_root = tmp_path / "work"
    _execution_dir(work_root)
    write_owner_marker(work_root / "exec-1", {"execution_id": "exec-1", "lease_id": "lease-new"})

    def raise_terminal(*args: object, **kwargs: object) -> dict | None:
        raise DirectUploadUnavailable("HTTP 503")

    monkeypatch.setattr("worker.upload.queue.upload_artifact_direct", raise_terminal)
    client = _MidBulkLostClient()
    registry = BatchHeartbeatRegistry()
    queue = _queue(client, registry=registry)
    specs = {
        "output.json": {"url": "https://x", "storage_key": "k"},
        "second.json": {"url": "https://y", "storage_key": "j"},
    }

    def gated_refresh(execution_id: str, lease_id: str):
        if not client.upload_entered.is_set():
            client.upload_entered.set()
            assert client.release_upload.wait(10)
        else:
            client.uploads_after_release += 1
        return 200, specs

    client.refresh_artifact_uploads = gated_refresh  # type: ignore[method-assign]
    task = _task(work_root, expected_outputs=("output.json", "second.json"), artifact_uploads=specs)
    (work_root / "exec-1" / "job" / "second.json").write_text("{}", encoding="utf-8")
    queue.submit(task)
    assert client.upload_entered.wait(10), "the spool refresh never started"
    registry.register("exec-1", "lease-new", threading.Event())
    client.release_upload.set()

    assert _wait_depth_zero(queue)
    assert queue.depth == 0
    assert client.uploads_after_release == 0, "the condemned spool loop kept refreshing"
    assert client.reports == []
    assert not (work_root / "exec-1" / PENDING_FILENAME).exists()
    assert (work_root / "exec-1").is_dir()


def test_ownership_loss_wakes_spool_backoff_and_releases_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(upload_queue, "_RETRY_BASE_SECONDS", 60.0)
    work_root = tmp_path / "work"
    _execution_dir(work_root)
    write_owner_marker(work_root / "exec-1", {"execution_id": "exec-1", "lease_id": "lease-new"})
    client = _MidBulkLostClient()
    client.refresh_calls = 0
    registry = BatchHeartbeatRegistry()
    queue = _queue(client, registry=registry)
    outcomes: list[str] = []
    monkeypatch.setattr(
        upload_queue.report_events,
        "note_execution_reported",
        lambda _task, outcome: outcomes.append(outcome),
    )
    backoff_started = threading.Event()

    def unavailable(execution_id: str, lease_id: str):
        client.refresh_calls += 1
        backoff_started.set()
        return 503, {}

    client.refresh_artifact_uploads = unavailable  # type: ignore[method-assign]
    task = _task(
        work_root,
        artifact_uploads={"output.json": {"url": "https://x", "storage_key": "k"}},
    )
    queue.submit(task)
    assert backoff_started.wait(10)

    new_lost = threading.Event()
    registry.register("exec-1", "lease-new", new_lost)
    handed_off: list[bool] = []
    waiter = threading.Thread(
        target=lambda: handed_off.append(
            queue.wait_for_prior_upload("exec-1", "lease-new", threading.Event())
        )
    )
    waiter.start()
    waiter.join(timeout=2)
    try:
        assert not waiter.is_alive(), "ownership loss did not wake the 60s spool backoff"
        assert handed_off == [True]
        assert outcomes == ["lost"]
        assert queue.depth == 0
        assert client.refresh_calls == 1
        assert client.reports == []
        assert task.ownership_lost.is_set()
        assert not new_lost.is_set()
        assert not (work_root / "exec-1" / PENDING_FILENAME).exists()
        assert [entry.lease_id for entry in registry.snapshot()] == ["lease-new"]
    finally:
        queue._stop.set()
        queue.shutdown()
        waiter.join(timeout=2)
