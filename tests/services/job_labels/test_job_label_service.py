from __future__ import annotations

from contextlib import contextmanager

import pytest

from server.app.jobs.queries.job_filtering import JobListFilter
from server.app.services.job_label_catalog import LegacyJobLabelRevisionAllocator
from server.app.services.job_labels import JobLabelService
from server.app.services.job_list_queries import JobListQueryService


def _workspace_with_job(job_db) -> tuple[str, str]:
    workspace_id = str(job_db.create_workspace("label-service")["id"])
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
    user = job_db.create_user(f"service-actor-{workspace_id}", password_hash=None)
    job_db.upsert_workspace_member(workspace_id, user["id"], "editor")
    return user


class RecordingBuffer:
    def __init__(self, job_db) -> None:
        self.job_db = job_db
        self.calls: list[tuple[str, str]] = []
        self.catalog_calls: list[str] = []
        self.labels_at_event: list[dict[str, list[str]]] = []

    def record_job_label_catalog_changed(self, workspace_id: str) -> None:
        self.catalog_calls.append(workspace_id)

    def record_job_updated(self, workspace_id: str, job_id: str) -> None:
        self.calls.append((workspace_id, job_id))
        self.labels_at_event.append(self.job_db.list_job_labels(workspace_id, [job_id]))


def test_only_actual_inserts_invalidate_cache_and_emit_post_commit_events(
    job_db, settings, monkeypatch
) -> None:
    workspace_id, job_id = _workspace_with_job(job_db)
    actor = _actor(job_db, workspace_id)
    list_queries = JobListQueryService(job_db, settings)
    buffer = RecordingBuffer(job_db)
    invalidated: list[str] = []
    real_invalidate = list_queries.invalidate_workspace

    def invalidate(workspace: str) -> None:
        invalidated.append(workspace)
        real_invalidate(workspace)

    monkeypatch.setattr(list_queries, "invalidate_workspace", invalidate)
    assert list_queries.facets(workspace_id, JobListFilter(label="Batch"))["total"] == 0
    service = JobLabelService(
        job_db,
        list_queries,
        job_event_buffer=buffer,
        legacy_revision_allocator=LegacyJobLabelRevisionAllocator(job_db),
    )

    first = service.batch_add_label(workspace_id, [job_id], "Batch", actor=actor)
    assert first == {
        "label": "Batch",
        "label_id": job_db.list_workspace_job_labels(workspace_id)["labels"][0]["id"],
        "selected_count": 1,
        "added_count": 1,
        "existing_count": 0,
    }
    assert invalidated == [workspace_id]
    assert buffer.catalog_calls == [workspace_id]
    assert buffer.calls == [(workspace_id, job_id)]
    assert buffer.labels_at_event == [{job_id: ["Batch"]}]
    fresh = list_queries.facets(workspace_id, JobListFilter(label="Batch"))
    assert fresh["total"] == 1
    assert fresh["label_counts"] == {"Batch": 1}

    repeat = service.batch_add_label(workspace_id, [job_id], "Batch", actor=actor)
    assert repeat["added_count"] == 0
    assert repeat["existing_count"] == 1
    assert invalidated == [workspace_id]
    assert buffer.calls == [(workspace_id, job_id)]


def test_post_insert_failure_rolls_back_without_cache_or_event_side_effects(
    job_db, settings, monkeypatch
) -> None:
    workspace_id, job_id = _workspace_with_job(job_db)
    actor = _actor(job_db, workspace_id)
    list_queries = JobListQueryService(job_db, settings)
    buffer = RecordingBuffer(job_db)
    invalidated: list[str] = []
    monkeypatch.setattr(
        list_queries, "invalidate_workspace", lambda workspace: invalidated.append(workspace)
    )
    real_write = job_db.write

    @contextmanager
    def failing_write():
        with real_write() as conn:

            class Cursor:
                def fetchall(self):
                    raise RuntimeError("injected after INSERT")

            class Conn:
                def execute(self, statement, params=()):
                    cursor = conn.execute(statement, params)
                    if "returning job_id" in str(statement).lower():
                        return Cursor()
                    return cursor

            yield Conn()

    monkeypatch.setattr(job_db, "write", failing_write)
    service = JobLabelService(
        job_db,
        list_queries,
        job_event_buffer=buffer,
        legacy_revision_allocator=LegacyJobLabelRevisionAllocator(job_db),
    )
    with pytest.raises(RuntimeError, match="injected after INSERT"):
        service.batch_add_label(workspace_id, [job_id], "Batch", actor=actor)

    assert invalidated == []
    assert buffer.calls == []
    assert job_db.list_job_labels(workspace_id, [job_id]) == {job_id: []}
