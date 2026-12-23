from __future__ import annotations

import asyncio
import json

from server.app.events.aggregator import WorkspaceJobEventAggregator
from server.app.events.buffer import JobEventBuffer
from server.app.events.bus import InProcessEventBus, workspace_channel
from server.app.events.sse import JobEventManager


class FakeQueries:
    def __init__(self) -> None:
        self.summary_calls: list[tuple[str, list[str]]] = []

    def list_patch_summaries(self, workspace_id, job_ids):
        self.summary_calls.append((workspace_id, list(job_ids)))
        return []

    def count_jobs_by_status(self, workspace_id):
        return {"pending": 0}


class FakeBus:
    def __init__(self) -> None:
        self.payloads: list[tuple[str, dict]] = []

    def publish(self, channel: str, payload: str, *, replaceable: bool = False) -> None:
        self.payloads.append((channel, json.loads(payload)))


def test_zero_job_catalog_change_compacts_and_flushes_with_revision() -> None:
    buffer = JobEventBuffer(max_events=10)
    first = buffer.record_job_label_catalog_changed("ws1")
    second = buffer.record_job_label_catalog_changed("ws1")
    queries = FakeQueries()
    bus = FakeBus()
    WorkspaceJobEventAggregator(buffer, queries, bus).flush_once()

    catalog = [
        payload for _, payload in bus.payloads if payload["type"] == "job_label_catalog_changed"
    ]
    assert catalog == [
        {"type": "job_label_catalog_changed", "workspace_id": "ws1", "revision": second}
    ]
    assert second > first
    assert queries.summary_calls == []


def test_catalog_overflow_requires_resync_instead_of_publishing_partial_catalog() -> None:
    buffer = JobEventBuffer(max_events=1)
    buffer.record_job_label_catalog_changed("ws1")
    buffer.record_job_label_catalog_changed("ws1")
    bus = FakeBus()
    WorkspaceJobEventAggregator(buffer, FakeQueries(), bus).flush_once()

    types = [payload["type"] for _, payload in bus.payloads]
    assert "job_label_catalog_changed" not in types
    resync = next(payload for _, payload in bus.payloads if payload["type"] == "resync_required")
    assert resync["workspace_id"] == "ws1"
    assert resync["reason"] == "event_buffer_overflow"


def test_catalog_and_job_updates_share_one_compacted_flush() -> None:
    buffer = JobEventBuffer(max_events=10)
    catalog_revision = buffer.record_job_label_catalog_changed("ws1")
    job_revision = buffer.record_job_updated("ws1", "job1")
    bus = FakeBus()
    WorkspaceJobEventAggregator(buffer, FakeQueries(), bus).flush_once()

    catalog = next(
        payload for _, payload in bus.payloads if payload["type"] == "job_label_catalog_changed"
    )
    patch = next(payload for _, payload in bus.payloads if payload["type"] == "job_patch_batch")
    assert catalog["revision"] == catalog_revision
    assert patch["revision"] == job_revision


def test_legacy_manager_broadcasts_catalog_change() -> None:
    bus = InProcessEventBus()
    bus.attach_loop(asyncio.new_event_loop())
    manager = JobEventManager(bus)
    queue = bus.subscribe(workspace_channel("ws1"))

    manager.broadcast_job_label_catalog_changed("ws1", 1)
    manager.broadcast_job_label_catalog_changed("ws1", 2)

    first = json.loads(queue.get_nowait())
    second = json.loads(queue.get_nowait())
    assert first["type"] == second["type"] == "job_label_catalog_changed"
    assert first["workspace_id"] == second["workspace_id"] == "ws1"
    assert second["revision"] > first["revision"]
