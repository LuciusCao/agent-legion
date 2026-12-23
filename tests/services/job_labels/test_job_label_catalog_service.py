from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from server.app.events.bus import InProcessEventBus, workspace_channel
from server.app.events.sse import JobEventManager
from server.app.jobs.queries.job_filtering import JobListFilter
from server.app.services.job_errors import ConflictError
from server.app.services.job_label_catalog import (
    JobLabelCatalogService,
    LegacyJobLabelRevisionAllocator,
)
from server.app.services.job_list_queries import JobListQueryService
from server.app.services.job_service_factory import JobServices
from server.app.services.workspace_execution_configuration import (
    WorkspaceExecutionConfigurationService,
)


def _workspace_job(job_db, slug: str = "catalog-service") -> tuple[str, str]:
    workspace_id = str(job_db.create_workspace(slug)["id"])
    job_id = str(
        job_db.create_job(
            workspace_id=workspace_id,
            workflow_key=workspace_id,
            source_type="question_id",
            source_id="one",
            run_id="",
            title="one",
            node_keys=[],
        )["id"]
    )
    return workspace_id, job_id


def _actor(job_db, workspace_id: str) -> dict:
    user = job_db.create_user(f"actor-{workspace_id}", password_hash=None)
    job_db.upsert_workspace_member(workspace_id, user["id"], "editor")
    return user


class RecordingBuffer:
    def __init__(self, job_db) -> None:
        self.job_db = job_db
        self.catalog_calls: list[str] = []
        self.job_calls: list[tuple[str, str]] = []
        self.details_at_event: list[dict[str, list[dict[str, str]]]] = []

    def record_job_label_catalog_changed(self, workspace_id: str) -> int:
        self.catalog_calls.append(workspace_id)
        return len(self.catalog_calls)

    def record_job_updated(self, workspace_id: str, job_id: str) -> int:
        self.job_calls.append((workspace_id, job_id))
        self.details_at_event.append(
            self.job_db.list_job_label_projection(workspace_id, [job_id])[1]
        )
        return len(self.job_calls) + len(self.catalog_calls)


def test_zero_association_create_emits_catalog_event_and_noop_has_no_effects(
    job_db, settings, monkeypatch
) -> None:
    workspace_id, _ = _workspace_job(job_db)
    actor = _actor(job_db, workspace_id)
    queries = JobListQueryService(job_db, settings)
    buffer = RecordingBuffer(job_db)
    invalidated: list[str] = []
    monkeypatch.setattr(queries, "invalidate_workspace", lambda ws: invalidated.append(ws))
    service = JobLabelCatalogService(
        job_db,
        queries,
        job_event_buffer=buffer,
        legacy_revision_allocator=LegacyJobLabelRevisionAllocator(job_db),
    )

    created = service.create(workspace_id, "Batch", None, actor)
    assert created["job_count"] == 0
    assert created["color"] == "blue"
    assert invalidated == [workspace_id]
    assert buffer.catalog_calls == [workspace_id]
    assert buffer.job_calls == []

    unchanged = service.update(workspace_id, created["id"], "Batch", "blue", actor)
    assert unchanged == created
    assert invalidated == [workspace_id]
    assert buffer.catalog_calls == [workspace_id]
    with pytest.raises(ConflictError):
        service.create(workspace_id, " Batch ", "red", actor)
    assert invalidated == [workspace_id]
    assert buffer.catalog_calls == [workspace_id]


def test_manager_only_label_services_share_monotonic_legacy_revisions(job_db, settings) -> None:
    workspace_id, job_id = _workspace_job(job_db, "catalog-service-shared-legacy")
    actor = _actor(job_db, workspace_id)
    bus = InProcessEventBus()
    bus.attach_loop(asyncio.new_event_loop())
    manager = JobEventManager(bus)
    queue = bus.subscribe(workspace_channel(workspace_id))
    services = JobServices(
        job_db,
        settings,
        WorkspaceExecutionConfigurationService(job_db),
        manager,
        None,
    )

    services.labels.batch_add_label(workspace_id, [job_id], "First", actor=actor)
    services.label_catalog.create(workspace_id, "Second", "red", actor)
    services.labels.batch_add_label(workspace_id, [job_id], "Third", actor=actor)

    payloads = []
    while not queue.empty():
        payloads.append(json.loads(queue.get_nowait()))
    assert [payload["type"] for payload in payloads] == [
        "job_label_catalog_changed",
        "job_updated",
        "job_label_catalog_changed",
        "job_label_catalog_changed",
        "job_updated",
    ]
    revisions = [
        payload["revision"]
        for payload in payloads
        if payload["type"] == "job_label_catalog_changed"
    ]
    assert len(revisions) == len(set(revisions)) == 3
    assert revisions == list(range(revisions[0], revisions[0] + 3))
    watermark = 0
    visible = []
    for revision in revisions:
        if revision > watermark:
            visible.append(revision)
            watermark = revision
    assert visible == revisions


def test_legacy_allocator_lock_has_deterministic_interleaving(job_db, monkeypatch) -> None:
    workspace_id = "catalog-allocator-deterministic"
    bus = InProcessEventBus()
    bus.attach_loop(asyncio.new_event_loop())
    manager = JobEventManager(bus)
    queue = bus.subscribe(workspace_channel(workspace_id))
    allocator = LegacyJobLabelRevisionAllocator(job_db)
    first_allocated = threading.Event()
    second_attempted = threading.Event()
    second_allocated = threading.Event()
    second_published = threading.Event()
    allow_first_publish = threading.Event()
    revisions: list[int] = []
    call_count = 0
    count_lock = threading.Lock()
    second_ident = 0
    real_next = allocator._buffer.next_revision
    real_publish = manager.broadcast_job_label_catalog_changed

    def next_revision() -> int:
        if threading.get_ident() == second_ident:
            second_allocated.set()
        return real_next()

    def publish(workspace: str, revision: int) -> None:
        nonlocal call_count
        with count_lock:
            call_count += 1
            index = call_count
        if index == 1:
            first_allocated.set()
            if not allow_first_publish.wait(timeout=10):
                raise TimeoutError("first publish was not released")
        real_publish(workspace, revision)
        revisions.append(revision)
        if index == 2:
            second_published.set()

    monkeypatch.setattr(allocator._buffer, "next_revision", next_revision)
    monkeypatch.setattr(manager, "broadcast_job_label_catalog_changed", publish)
    first = threading.Thread(target=allocator.broadcast, args=(manager, workspace_id))

    def second_broadcast() -> None:
        nonlocal second_ident
        second_ident = threading.get_ident()
        second_attempted.set()
        allocator.broadcast(manager, workspace_id)

    second = threading.Thread(target=second_broadcast)
    first.start()
    try:
        assert first_allocated.wait(timeout=10)
        second.start()
        assert second_attempted.wait(timeout=10)
        if allocator._lock.locked():
            assert not second_allocated.is_set()
            assert not second_published.is_set()
        else:
            assert second_allocated.wait(timeout=10)
            assert second_published.wait(timeout=10)
    finally:
        allow_first_publish.set()
    first.join(timeout=15)
    second.join(timeout=15)
    assert not first.is_alive() and not second.is_alive()
    assert revisions == [1, 2]
    assert json.loads(queue.get_nowait())["revision"] == 1
    assert json.loads(queue.get_nowait())["revision"] == 2


def test_legacy_allocator_releases_lock_after_publish_failure(job_db, monkeypatch) -> None:
    workspace_id = "catalog-allocator-publish-failure"
    bus = InProcessEventBus()
    bus.attach_loop(asyncio.new_event_loop())
    manager = JobEventManager(bus)
    queue = bus.subscribe(workspace_channel(workspace_id))
    allocator = LegacyJobLabelRevisionAllocator(job_db)
    real_publish = manager.broadcast_job_label_catalog_changed
    attempts = 0

    def fail_once(workspace: str, revision: int) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("injected publish failure")
        real_publish(workspace, revision)

    monkeypatch.setattr(manager, "broadcast_job_label_catalog_changed", fail_once)
    with pytest.raises(RuntimeError, match="injected publish failure"):
        allocator.broadcast(manager, workspace_id)
    allocator.broadcast(manager, workspace_id)
    assert json.loads(queue.get_nowait())["revision"] == 2


def test_legacy_revision_allocator_serializes_concurrency(job_db) -> None:
    workspace_id = "catalog-allocator-concurrency"
    bus = InProcessEventBus()
    bus.attach_loop(asyncio.new_event_loop())
    manager = JobEventManager(bus)
    queue = bus.subscribe(workspace_channel(workspace_id))
    allocator = LegacyJobLabelRevisionAllocator(job_db)
    barrier = threading.Barrier(4)

    def publish(_: int) -> None:
        barrier.wait(timeout=10)
        allocator.broadcast(manager, workspace_id)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(publish, range(16)))
    revisions = []
    while not queue.empty():
        payload = json.loads(queue.get_nowait())
        assert payload["type"] == "job_label_catalog_changed"
        revisions.append(payload["revision"])
    assert len(revisions) == len(set(revisions)) == 16
    assert revisions == list(range(revisions[0], revisions[0] + 16))


def test_legacy_manager_uses_db_backed_catalog_revisions(job_db, settings) -> None:
    workspace_id, _ = _workspace_job(job_db, "catalog-service-legacy")
    actor = _actor(job_db, workspace_id)
    bus = InProcessEventBus()
    bus.attach_loop(asyncio.new_event_loop())
    manager = JobEventManager(bus)
    queue = bus.subscribe(workspace_channel(workspace_id))
    service = JobLabelCatalogService(
        job_db,
        JobListQueryService(job_db, settings),
        job_event_manager=manager,
        legacy_revision_allocator=LegacyJobLabelRevisionAllocator(job_db),
    )

    service.create(workspace_id, "First", "blue", actor)
    service.create(workspace_id, "Second", "red", actor)

    first = json.loads(queue.get_nowait())
    second = json.loads(queue.get_nowait())
    assert first["type"] == second["type"] == "job_label_catalog_changed"
    assert 0 < first["revision"] < second["revision"]
    with job_db.read() as conn:
        sequence = conn.execute("select value from job_event_seq where id=1").fetchone()
    assert sequence is not None and sequence["value"] >= second["revision"]


def test_recolor_invalidates_warm_cache_and_updates_visible_jobs_after_commit(
    job_db, settings
) -> None:
    workspace_id, first = _workspace_job(job_db, "catalog-service-recolor")
    second = str(
        job_db.create_job(
            workspace_id=workspace_id,
            workflow_key=workspace_id,
            source_type="question_id",
            source_id="two",
            run_id="",
            title="two",
            node_keys=[],
        )["id"]
    )
    actor = _actor(job_db, workspace_id)
    label = job_db.create_workspace_job_label(workspace_id, "Batch", "blue", actor).label
    assert label is not None
    job_db.add_job_labels_authorized(
        workspace_id, [first, second], label_id=label["id"], actor=actor
    )
    run = job_db.create_run(
        workspace_id,
        "run_expansion_planning",
        {"case": "catalog-service"},
        workspace_id=workspace_id,
    )
    internal = str(
        job_db.create_job(
            workspace_id=workspace_id,
            workflow_key=workspace_id,
            source_type="question_id",
            source_id="internal",
            run_id=str(run["id"]),
            title="internal",
            node_keys=[],
        )["id"]
    )
    with job_db.write() as conn:
        conn.execute(
            "insert into job_labels(job_id, label, label_id) values (%s, 'Batch', %s)",
            (internal, label["id"]),
        )
    queries = JobListQueryService(job_db, settings)
    assert queries.facets(workspace_id, JobListFilter())["label_colors"] == {"Batch": "blue"}
    buffer = RecordingBuffer(job_db)
    service = JobLabelCatalogService(
        job_db,
        queries,
        job_event_buffer=buffer,
        legacy_revision_allocator=LegacyJobLabelRevisionAllocator(job_db),
    )

    updated = service.update(workspace_id, label["id"], None, "red", actor)

    assert updated["color"] == "red"
    assert buffer.catalog_calls == [workspace_id]
    assert buffer.job_calls == [(workspace_id, job_id) for job_id in sorted((first, second))]
    assert all(
        details[job_id][0]["color"] == "red"
        for (_, job_id), details in zip(buffer.job_calls, buffer.details_at_event, strict=True)
    )
    assert queries.facets(workspace_id, JobListFilter())["label_colors"] == {"Batch": "red"}
    assert internal not in [job_id for _, job_id in buffer.job_calls]


def test_remove_and_workspace_delete_emit_only_actual_visible_job_changes(job_db, settings) -> None:
    workspace_id, first = _workspace_job(job_db, "catalog-service-delete")
    second = str(
        job_db.create_job(
            workspace_id=workspace_id,
            workflow_key=workspace_id,
            source_type="question_id",
            source_id="two",
            run_id="",
            title="two",
            node_keys=[],
        )["id"]
    )
    actor = _actor(job_db, workspace_id)
    label = job_db.create_workspace_job_label(workspace_id, "Batch", "blue", actor).label
    assert label is not None
    job_db.add_job_labels_authorized(
        workspace_id, [first, second], label_id=label["id"], actor=actor
    )
    buffer = RecordingBuffer(job_db)
    service = JobLabelCatalogService(
        job_db,
        JobListQueryService(job_db, settings),
        job_event_buffer=buffer,
        legacy_revision_allocator=LegacyJobLabelRevisionAllocator(job_db),
    )

    removed = service.remove_association(workspace_id, first, label["id"], actor)
    assert removed["removed"] is True
    assert removed["label"]["job_count"] == 1
    assert buffer.catalog_calls == []
    assert buffer.job_calls == [(workspace_id, first)]
    assert job_db.get_job(first) is not None

    repeated = service.remove_association(workspace_id, first, label["id"], actor)
    assert repeated["removed"] is False
    assert buffer.job_calls == [(workspace_id, first)]
    deleted = service.delete(workspace_id, label["id"], actor)
    assert deleted == {"id": label["id"], "removed_job_count": 1}
    assert buffer.catalog_calls == [workspace_id]
    assert buffer.job_calls == [(workspace_id, first), (workspace_id, second)]
    assert job_db.get_job(first) is not None and job_db.get_job(second) is not None
