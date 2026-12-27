"""Worker-owned bounded artifact spool recovery (#1695 Build B)."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import requests

from tests.workers.upload_queue_testlib import QueueFakeClient, _execution_dir, _queue, _task
from worker.artifact import upload as artifact_upload
from worker.artifact.upload_errors import DirectUploadError
from worker.execution.heartbeat_batch import BatchHeartbeatRegistry, batch_heartbeat_loop
from worker.upload import marker as upload_marker
from worker.upload import queue as upload_queue
from worker.upload import refresh as upload_refresh
from worker.upload.queue import PENDING_FILENAME, UploadTask

pytestmark = pytest.mark.no_db

PAYLOAD = b"spooled-artifact" * 100
HASH = hashlib.sha256(PAYLOAD).hexdigest()
KEY = "jobs-staging/ws-1/job-1/lease-1/worker/output.json"
SPEC = {"storage_key": KEY, "url": "https://s3.test/put/original?sig=secret"}


class RefreshClient(QueueFakeClient):
    def __init__(self, *args: Any, refresh_status: int = 200, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.refresh_status = refresh_status
        self.refresh_calls = 0
        self.refreshed_spec = dict(SPEC)
        self.empty_refresh = False
        self.now = 0.0
        self.last_heartbeat = 0.0
        self.lease_ttl = 1.0
        self.batch_calls: list[list[tuple[str, str]]] = []
        self.requeued: list[str] = []

    def refresh_artifact_uploads(
        self, execution_id: str, lease_id: str
    ) -> tuple[int, dict[str, dict[str, str]]]:
        self.refresh_calls += 1
        self.refreshed_spec = {
            **self.refreshed_spec,
            "url": f"https://s3.test/put/refreshed-{self.refresh_calls}?sig=memory-only",
        }
        if self.empty_refresh:
            return self.refresh_status, {}
        return self.refresh_status, (
            {"output.json": dict(self.refreshed_spec)} if self.refresh_status == 200 else {}
        )

    def heartbeat_batch(self, leases: list[tuple[str, str]]) -> tuple[int, dict]:
        self.batch_calls.append(list(leases))
        self.last_heartbeat = self.now
        return 200, {
            "renewed": [execution_id for execution_id, _ in leases],
            "lost": [],
            "cancelled_execution_ids": [],
        }

    def expire_stale_lease(self) -> bool:
        if self.now - self.last_heartbeat <= self.lease_ttl:
            return False
        self.requeued.append("lease-new")
        return True


def _wait_for(predicate: Any, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("condition did not become true before timeout")
        time.sleep(0.005)


def _direct_task(work_root: Path, **kwargs: Any) -> UploadTask:
    return _task(
        work_root,
        job_id="job-1",
        workspace_id="ws-1",
        execution_generation=7,
        artifact_uploads={"output.json": dict(SPEC)},
        **kwargs,
    )


def _fake_put(monkeypatch: pytest.MonkeyPatch, statuses: list[int]) -> list[str]:
    remaining = list(statuses)
    urls: list[str] = []

    def _put(url: str, stream: Any, size_bytes: int) -> int:
        urls.append(url)
        assert stream.read() == PAYLOAD
        return remaining.pop(0)

    monkeypatch.setattr(artifact_upload, "_put_stream", _put)
    monkeypatch.setattr(artifact_upload, "_RETRY_BASE_SECONDS", 0.001)
    monkeypatch.setattr(upload_queue, "_RETRY_BASE_SECONDS", 0.001)
    return urls


def _marker(work_root: Path) -> dict[str, Any]:
    return json.loads((work_root / "exec-1" / PENDING_FILENAME).read_text(encoding="utf-8"))


def test_marker_v2_persists_identity_and_spool_without_presigned_url(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    _execution_dir(work_root)
    stop = threading.Event()
    stop.set()
    queue = _queue(RefreshClient(), stop=stop)
    task = _direct_task(work_root)

    queue.submit(task)
    queue.shutdown()

    payload = _marker(work_root)
    assert payload["version"] == 2
    assert payload["job_id"] == "job-1"
    assert payload["workspace_id"] == "ws-1"
    assert payload["execution_id"] == "exec-1"
    assert payload["node_key"] == "node_a"
    assert payload["lease_id"] == "lease-1"
    assert payload["execution_generation"] == 7
    assert payload["artifact_uploads"] == {"output.json": {"storage_key": KEY}}
    assert payload["artifact_spool"][0] == {
        "name": "output.json",
        "storage_key": KEY,
        "size_bytes": 0,
        "sha256": "",
        "spooled_at": payload["artifact_spool"][0]["spooled_at"],
        "attempt": 0,
        "uploaded": False,
    }
    assert payload["artifact_spool"][0]["spooled_at"]
    assert "sig=secret" not in json.dumps(payload)
    assert "https://s3.test/put" not in json.dumps(payload)


def test_unavailable_records_hash_size_attempt_before_retry(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "output.json").write_bytes(PAYLOAD)
    stop = threading.Event()
    calls = 0

    def _put(url: str, stream: Any, size_bytes: int) -> int:
        nonlocal calls
        calls += 1
        if calls == 3:
            stop.set()
        return 503

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(artifact_upload, "_put_stream", _put)
    monkeypatch.setattr(artifact_upload, "_RETRY_BASE_SECONDS", 0.001)
    try:
        queue = _queue(RefreshClient(), stop=stop)
        queue.submit(_direct_task(work_root))
        queue.shutdown()
    finally:
        monkeypatch.undo()

    record = _marker(work_root)["artifact_spool"][0]
    assert record["size_bytes"] == len(PAYLOAD)
    assert record["sha256"] == HASH
    assert record["attempt"] == 1
    assert record["uploaded"] is False


def test_stale_claim_url_is_refreshed_before_first_put(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "output.json").write_bytes(PAYLOAD)
    expired_url = "https://s3.test/put/expired-claim-url?sig=expired"
    client = RefreshClient()
    queue = _queue(client)
    urls = _fake_put(monkeypatch, [200])
    task = _direct_task(work_root)
    task.artifact_uploads = {"output.json": {**SPEC, "url": expired_url}}

    queue.submit(task)
    queue.shutdown()

    assert client.refresh_calls == 1
    assert len(urls) == 1
    assert urls[0].startswith("https://s3.test/put/refreshed-1")
    assert expired_url not in urls
    assert client.uploads == {}
    assert len(client.reports) == 1
    assert client.reports[0]["status"] == "completed"
    assert client.reports[0]["output_artifacts"] == {
        "output.json": {"storage_key": KEY, "size_bytes": len(PAYLOAD), "content_hash": HASH}
    }


@pytest.mark.parametrize("restored", [False, True], ids=["claim", "marker"])
def test_malformed_sibling_spec_fails_before_refresh_without_heartbeat_leak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restored: bool
) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "second.json").write_bytes(PAYLOAD)
    second_key = "jobs-staging/ws-1/job-1/exec-1/second.json"
    task = _direct_task(work_root, expected_outputs=("output.json", "second.json"))
    task.artifact_uploads = {
        "output.json": dict(SPEC),
        "second.json": "not-a-mapping",
    }
    refreshed = {
        "output.json": dict(SPEC),
        "second.json": {"storage_key": second_key, "url": "https://s3.test/put/second"},
    }
    client = RefreshClient()

    def refresh_specs(execution_id: str, lease_id: str) -> tuple[int, dict[str, dict[str, str]]]:
        client.refresh_calls += 1
        return 200, refreshed

    client.refresh_artifact_uploads = refresh_specs  # type: ignore[method-assign]
    registry = BatchHeartbeatRegistry()
    queue = _queue(client, registry=registry)
    urls = _fake_put(monkeypatch, [])
    try:
        if restored:
            payload = task.to_json()
            payload["artifact_uploads"]["second.json"] = "not-a-mapping"
            (execution_dir / PENDING_FILENAME).write_text(json.dumps(payload), encoding="utf-8")
            assert queue.restore(work_root) == 1
        else:
            queue.submit(task)
    finally:
        queue.shutdown()

    assert client.refresh_calls == 0
    assert urls == []
    assert client.uploads == {}
    assert len(client.reports) == 1
    report = client.reports[0]
    assert report["status"] == "failed"
    assert report["output_artifacts"] == {}
    assert "unexpected type" in report["error_message"]
    assert "not-a-mapping" not in report["error_message"]
    assert str(execution_dir) not in report["error_message"]
    assert registry.snapshot() == []
    assert not (execution_dir / PENDING_FILENAME).exists()
    assert queue.depth == 0


def test_unavailable_refreshes_same_key_and_recovers_without_cas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "output.json").write_bytes(PAYLOAD)
    urls = _fake_put(monkeypatch, [503, 503, 503, 200])
    client = RefreshClient()
    queue = _queue(client)

    queue.submit(_direct_task(work_root))
    queue.shutdown()

    assert client.refresh_calls == 2
    assert urls[:3] == ["https://s3.test/put/refreshed-1?sig=memory-only"] * 3
    assert urls[3] == "https://s3.test/put/refreshed-2?sig=memory-only"
    assert client.uploads == {}
    assert len(client.reports) == 1
    assert client.reports[0]["status"] == "completed"
    assert client.reports[0]["output_artifacts"] == {
        "output.json": {"storage_key": KEY, "size_bytes": len(PAYLOAD), "content_hash": HASH}
    }
    assert not (work_root / "exec-1").exists()


def test_v2_restart_refreshes_expired_url_and_only_redoes_transfer(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "output.json").write_bytes(PAYLOAD)
    seed = _direct_task(work_root)
    (execution_dir / PENDING_FILENAME).write_text(json.dumps(seed.to_json()), encoding="utf-8")
    client = RefreshClient()
    queue = _queue(client)
    monkeypatch = pytest.MonkeyPatch()
    urls = _fake_put(monkeypatch, [200])
    try:
        assert queue.restore(work_root) == 1
        queue.shutdown()
    finally:
        monkeypatch.undo()

    assert client.refresh_calls == 1
    assert len(urls) == 1 and "refreshed-1" in urls[0]
    assert client.uploads == {}
    assert len(client.reports) == 1
    assert client.reports[0]["output_artifacts"]["output.json"]["content_hash"] == HASH


def test_restart_after_put_skips_duplicate_upload_and_reports_one_ref(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "output.json").write_bytes(PAYLOAD)
    payload = _direct_task(work_root).to_json()
    payload["artifact_spool"] = [
        {
            "name": "output.json",
            "storage_key": KEY,
            "size_bytes": len(PAYLOAD),
            "sha256": HASH,
            "spooled_at": "2026-12-26T00:00:00+00:00",
            "attempt": 1,
            "uploaded": True,
        }
    ]
    (execution_dir / PENDING_FILENAME).write_text(json.dumps(payload), encoding="utf-8")
    client = RefreshClient()
    queue = _queue(client)
    monkeypatch = pytest.MonkeyPatch()
    urls = _fake_put(monkeypatch, [])
    try:
        assert queue.restore(work_root) == 1
        queue.shutdown()
    finally:
        monkeypatch.undo()

    assert urls == []
    assert client.refresh_calls == 0
    assert len(client.reports) == 1
    assert client.reports[0]["output_artifacts"]["output.json"]["storage_key"] == KEY


def test_finish_committed_then_409_cleans_spool_without_another_put(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "output.json").write_bytes(PAYLOAD)
    payload = _direct_task(work_root).to_json()
    payload["artifact_spool"][0].update(
        {"size_bytes": len(PAYLOAD), "sha256": HASH, "attempt": 1, "uploaded": True}
    )
    (execution_dir / PENDING_FILENAME).write_text(json.dumps(payload), encoding="utf-8")
    client = RefreshClient(report_status=409)
    queue = _queue(client)
    monkeypatch = pytest.MonkeyPatch()
    urls = _fake_put(monkeypatch, [])
    try:
        assert queue.restore(work_root) == 1
        queue.shutdown()
    finally:
        monkeypatch.undo()

    assert urls == []
    assert len(client.reports) == 1
    assert not (execution_dir / PENDING_FILENAME).exists()


def test_v1_marker_safely_uses_legacy_channel_without_refresh(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    payload = _direct_task(work_root).to_json()
    payload["version"] = 1
    payload.pop("artifact_uploads")
    payload.pop("artifact_spool")
    (execution_dir / PENDING_FILENAME).write_text(json.dumps(payload), encoding="utf-8")
    client = RefreshClient()
    queue = _queue(client)

    assert queue.restore(work_root) == 1
    queue.shutdown()

    assert client.refresh_calls == 0
    assert len(client.uploads) == 1
    assert len(client.reports) == 1
    assert client.reports[0]["output_artifacts"]["output.json"].startswith("sha256:")


def test_v2_restart_migrates_legacy_execution_key_to_lease_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "output.json").write_bytes(PAYLOAD)
    task = _direct_task(work_root)
    legacy_key = "jobs-staging/ws-1/job-1/exec-1/output.json"
    task.artifact_uploads["output.json"]["storage_key"] = legacy_key
    (execution_dir / PENDING_FILENAME).write_text(json.dumps(task.to_json()), encoding="utf-8")
    client = RefreshClient()
    queue = _queue(client)
    urls = _fake_put(monkeypatch, [200])

    assert queue.restore(work_root) == 1
    queue.shutdown()

    assert client.refresh_calls == 1
    assert len(urls) == 1 and "refreshed-1" in urls[0]
    assert client.uploads == {}
    assert len(client.reports) == 1
    assert client.reports[0]["status"] == "completed"
    assert client.reports[0]["output_artifacts"]["output.json"]["storage_key"] == KEY


@pytest.mark.parametrize(
    ("legacy_worker", "lease_host", "expected_status", "expected_key"),
    [
        (True, False, "completed", "jobs-staging/ws-1/job-1/exec-1/output.json"),
        (False, False, "completed", "jobs-staging/ws-1/job-1/exec-1/output.json"),
        (True, True, "failed", "jobs-staging/ws-1/job-1/exec-1/output.json"),
        (False, True, "completed", KEY),
    ],
    ids=[
        "old-worker-old-host",
        "new-worker-old-host",
        "old-worker-new-host",
        "new-worker-new-host",
    ],
)
def test_host_worker_rolling_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    legacy_worker: bool,
    lease_host: bool,
    expected_status: str,
    expected_key: str,
) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "output.json").write_bytes(PAYLOAD)
    task = _direct_task(work_root)
    legacy_key = "jobs-staging/ws-1/job-1/exec-1/output.json"
    task.artifact_uploads["output.json"]["storage_key"] = legacy_key
    (execution_dir / PENDING_FILENAME).write_text(json.dumps(task.to_json()), encoding="utf-8")
    if legacy_worker:
        monkeypatch.setattr(upload_refresh, "apply_refreshed", upload_marker.apply_refreshed)
    client = RefreshClient()
    client.refreshed_spec = {**SPEC, "storage_key": KEY if lease_host else legacy_key}
    queue = _queue(client)
    urls = _fake_put(monkeypatch, [200] if expected_status == "completed" else [])

    assert queue.restore(work_root) == 1
    queue.shutdown()

    assert client.refresh_calls == 1
    assert len(urls) == (1 if expected_status == "completed" else 0)
    assert client.uploads == {}
    assert len(client.reports) == 1
    assert client.reports[0]["status"] == expected_status
    if expected_status == "failed":
        assert client.reports[0]["output_artifacts"] == {}
        assert "storage_key mismatch" in client.reports[0]["error_message"]
    else:
        assert client.reports[0]["output_artifacts"]["output.json"]["storage_key"] == expected_key


def test_refresh_migration_keeps_uploaded_legacy_ref_and_updates_pending(tmp_path: Path) -> None:
    old = "jobs-staging/ws-1/job-1/exec-1"
    new = "jobs-staging/ws-1/job-1/lease-1/worker"
    task = _task(
        tmp_path,
        expected_outputs=("output.json", "second.json"),
        artifact_uploads={
            name: {"storage_key": f"{old}/{name}", "url": "https://s3.test/expired"}
            for name in ("output.json", "second.json")
        },
        artifact_spool={
            "output.json": {
                "name": "output.json",
                "storage_key": f"{old}/output.json",
                "size_bytes": len(PAYLOAD),
                "sha256": HASH,
                "spooled_at": "2026-12-26T00:00:00+00:00",
                "attempt": 1,
                "uploaded": True,
            },
            "second.json": {
                "name": "second.json",
                "storage_key": f"{old}/second.json",
                "size_bytes": len(PAYLOAD),
                "sha256": HASH,
                "spooled_at": "2026-12-26T00:00:00+00:00",
                "attempt": 0,
                "uploaded": False,
            },
        },
    )
    refreshed = {
        name: {"storage_key": f"{new}/{name}", "url": "https://s3.test/fresh"}
        for name in ("output.json", "second.json")
    }

    upload_refresh.apply_refreshed(task, refreshed)

    assert task.artifact_uploads["output.json"]["storage_key"] == f"{old}/output.json"
    assert task.artifact_uploads["second.json"]["storage_key"] == f"{new}/second.json"
    assert upload_marker.completed_refs(task)["output.json"]["storage_key"] == f"{old}/output.json"
    payload = task.to_json()
    assert "s3.test" not in json.dumps(payload)
    records = {record["name"]: record["storage_key"] for record in payload["artifact_spool"]}
    assert records == {
        name: payload["artifact_uploads"][name]["storage_key"]
        for name in ("output.json", "second.json")
    }


def test_refresh_rejection_leaves_all_specs_and_records_unchanged(tmp_path: Path) -> None:
    old = "jobs-staging/ws-1/job-1/exec-1"
    new = "jobs-staging/ws-1/job-1/lease-1/worker"
    task = _task(
        tmp_path,
        expected_outputs=("first.json", "second.json"),
        artifact_uploads={
            name: {"storage_key": f"{old}/{name}", "url": "https://s3.test/expired"}
            for name in ("first.json", "second.json")
        },
    )
    before = json.dumps(task.to_json(), sort_keys=True)
    refreshed = {
        "first.json": {"storage_key": f"{new}/first.json", "url": "https://s3.test/fresh"},
        "second.json": {"storage_key": "jobs-staging/other/key", "url": "https://s3.test/fresh"},
    }

    with pytest.raises(DirectUploadError, match="storage_key mismatch"):
        upload_refresh.apply_refreshed(task, refreshed)

    assert json.dumps(task.to_json(), sort_keys=True) == before
    assert task.artifact_uploads["first.json"]["storage_key"] == f"{old}/first.json"
    assert task.artifact_spool["first.json"]["storage_key"] == f"{old}/first.json"


def test_refresh_key_mismatch_is_rejected_not_spooled_or_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "output.json").write_bytes(PAYLOAD)
    urls = _fake_put(monkeypatch, [])
    seed = _direct_task(work_root)
    (execution_dir / PENDING_FILENAME).write_text(json.dumps(seed.to_json()), encoding="utf-8")
    client = RefreshClient()
    client.refreshed_spec = {**SPEC, "storage_key": "jobs-staging/other/key"}
    queue = _queue(client)

    assert queue.restore(work_root) == 1
    queue.shutdown()

    assert client.refresh_calls == 1
    assert urls == []
    assert client.uploads == {}
    assert len(client.reports) == 1
    assert client.reports[0]["status"] == "failed"
    assert "storage_key" in client.reports[0]["error_message"]
    assert not (execution_dir / PENDING_FILENAME).exists()


def test_refresh_transport_failure_retries_without_cas_or_recompute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "output.json").write_bytes(PAYLOAD)
    seed = _direct_task(work_root)
    (execution_dir / PENDING_FILENAME).write_text(json.dumps(seed.to_json()), encoding="utf-8")

    class FlakyRefreshClient(RefreshClient):
        def refresh_artifact_uploads(self, execution_id: str, lease_id: str):
            self.refresh_calls += 1
            if self.refresh_calls == 1:
                raise requests.ConnectionError("host unreachable")
            return 200, {"output.json": dict(SPEC)}

    client = FlakyRefreshClient()
    queue = _queue(client)
    urls = _fake_put(monkeypatch, [200])
    assert queue.restore(work_root) == 1
    queue.shutdown()

    assert client.refresh_calls == 2
    assert len(urls) == 1
    assert client.uploads == {}
    assert len(client.reports) == 1
    assert client.reports[0]["status"] == "completed"


def test_restore_arms_every_pending_lease_before_bulk_slots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_root = tmp_path / "work"
    expected = {("exec-1", "lease-1"), ("exec-2", "lease-2")}
    for execution_id, lease_id in expected:
        execution_dir = _execution_dir(work_root, execution_id)
        (execution_dir / "job" / "output.json").write_bytes(PAYLOAD)
        storage_key = f"jobs-staging/ws-1/job-1/{lease_id}/worker/output.json"
        task = _task(
            work_root,
            execution_id=execution_id,
            lease_id=lease_id,
            execution_generation=7,
            artifact_uploads={
                "output.json": {"storage_key": storage_key, "url": "https://s3.test/put/original"}
            },
        )
        (execution_dir / PENDING_FILENAME).write_text(json.dumps(task.to_json()), encoding="utf-8")

    client = RefreshClient(refresh_status=503)
    registry = BatchHeartbeatRegistry()
    stop = threading.Event()
    queue = _queue(client, stop=stop, registry=registry)
    queue.set_max_concurrency(1)
    coordinator = threading.Thread(
        target=batch_heartbeat_loop, args=(client, registry, stop, 0.01), daemon=True
    )
    reported: list[str] = []
    renewed_at: dict[tuple[str, str], float] = {}
    refresh_unavailable = threading.Event()
    registrations: list[tuple[str, str]] = []
    original_register = registry.register_upload
    original_report = client.report

    def register_upload(execution_id: str, lease_id: str, ownership_lost: threading.Event):
        registrations.append((execution_id, lease_id))
        return original_register(execution_id, lease_id, ownership_lost)

    def refresh(execution_id: str, lease_id: str):
        client.refresh_calls += 1
        if client.refresh_status != 200:
            refresh_unavailable.set()
            return client.refresh_status, {}
        return 200, {
            "output.json": {
                "storage_key": f"jobs-staging/ws-1/job-1/{lease_id}/worker/output.json",
                "url": f"https://s3.test/put/{execution_id}/refreshed",
            }
        }

    def heartbeat_batch(leases: list[tuple[str, str]]) -> tuple[int, dict]:
        for execution_id, lease_id in leases:
            renewed_at[(execution_id, lease_id)] = client.now
        client.batch_calls.append(list(leases))
        client.last_heartbeat = client.now
        return 200, {
            "renewed": [execution_id for execution_id, _ in leases],
            "lost": [],
            "cancelled_execution_ids": [],
        }

    def report(execution_id: str, lease_id: str, archive: Path):
        reported.append(execution_id)
        return original_report(execution_id, lease_id, archive)

    registry.register_upload = register_upload  # type: ignore[method-assign]
    client.refresh_artifact_uploads = refresh  # type: ignore[method-assign]
    client.heartbeat_batch = heartbeat_batch  # type: ignore[method-assign]
    client.report = report  # type: ignore[method-assign]
    urls = _fake_put(monkeypatch, [200, 200])
    coordinator.start()
    try:
        assert queue.restore(work_root) == 2
        assert refresh_unavailable.wait(5)
        assert {(entry.execution_id, entry.lease_id) for entry in registry.snapshot()} == expected
        assert sorted(registrations) == sorted(expected)
        _wait_for(lambda: all(lease in renewed_at for lease in expected))
        client.now += client.lease_ttl + 1
        _wait_for(lambda: all(renewed_at.get(lease) == client.now for lease in expected))
        expired = [
            execution_id
            for execution_id, lease_id in expected
            if client.now - renewed_at.get((execution_id, lease_id), -1e9) > client.lease_ttl
        ]
        assert expired == []
        assert sorted(registrations) == sorted(expected)

        client.refresh_status = 200
        _wait_for(lambda: len(reported) == 2)
    finally:
        stop.set()
        queue.shutdown()
        coordinator.join(timeout=2)

    assert sorted(reported) == ["exec-1", "exec-2"]
    assert len(client.reports) == 2
    assert len(urls) == 2
    assert client.uploads == {}
    assert sorted(registrations) == sorted(expected)
    assert registry.snapshot() == []
    for execution_id, _ in expected:
        assert not (work_root / execution_id / PENDING_FILENAME).exists()


@pytest.mark.parametrize("status", [200, 204, 404, 405])
def test_refresh_unsupported_host_keeps_lease_alive_and_spool_waiting(
    tmp_path: Path, status: int
) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "output.json").write_bytes(PAYLOAD)
    seed = _direct_task(work_root)
    (execution_dir / PENDING_FILENAME).write_text(json.dumps(seed.to_json()), encoding="utf-8")
    client = RefreshClient(refresh_status=status)
    client.empty_refresh = status == 200
    registry = BatchHeartbeatRegistry()
    stop = threading.Event()
    queue = _queue(client, stop=stop, registry=registry)
    coordinator = threading.Thread(
        target=batch_heartbeat_loop, args=(client, registry, stop, 0.01), daemon=True
    )
    coordinator.start()
    try:
        assert queue.restore(work_root) == 1
        _wait_for(lambda: client.refresh_calls >= 1)
        assert [(entry.execution_id, entry.lease_id) for entry in registry.snapshot()] == [
            ("exec-1", "lease-1")
        ]
        _wait_for(lambda: len(client.batch_calls) >= 1)
        client.now += client.lease_ttl + 1
        _wait_for(lambda: len(client.batch_calls) >= 2 and client.last_heartbeat == client.now)
        assert client.expire_stale_lease() is False
        assert client.requeued == []
        assert client.reports == []
        assert (execution_dir / PENDING_FILENAME).is_file()
    finally:
        stop.set()
        queue.shutdown()
        coordinator.join(timeout=2)

    assert registry.snapshot() == []  # shutdown may prune; unsupported may not
    assert (execution_dir / PENDING_FILENAME).is_file()


def test_lease_lost_during_refresh_discards_spool_without_report(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "output.json").write_bytes(PAYLOAD)
    seed = _direct_task(work_root)
    (execution_dir / PENDING_FILENAME).write_text(json.dumps(seed.to_json()), encoding="utf-8")
    client = RefreshClient(refresh_status=409)
    registry = BatchHeartbeatRegistry()
    queue = _queue(client, registry=registry)

    assert queue.restore(work_root) == 1
    queue.shutdown()

    assert client.reports == []
    assert registry.snapshot() == []
    assert not (execution_dir / PENDING_FILENAME).exists()
