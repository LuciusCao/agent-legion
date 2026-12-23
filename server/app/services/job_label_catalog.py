from __future__ import annotations

from collections.abc import Mapping
from threading import Lock
from typing import Any

from server.app.events.aggregator import (
    broadcast_job_update,
    record_job_label_catalog_change,
    record_job_update,
)
from server.app.events.buffer import JobEventBuffer
from server.app.jobs import JobQueries
from server.app.services.job_list_queries import JobListQueryService


class LegacyJobLabelRevisionAllocator:
    """Allocate and publish legacy catalog revisions in one locked DB-backed action."""

    def __init__(self, job_db: JobQueries) -> None:
        self._buffer = JobEventBuffer(db_path=job_db)
        self._lock = Lock()

    def broadcast(self, job_event_manager: Any, workspace_id: str) -> None:
        with self._lock:
            revision = self._buffer.next_revision()
            job_event_manager.broadcast_job_label_catalog_changed(workspace_id, revision)


def publish_job_label_effects(
    job_db: JobQueries,
    job_list_queries: JobListQueryService,
    job_event_manager: Any | None,
    job_event_buffer: Any | None,
    workspace_id: str,
    *,
    legacy_revision_allocator: LegacyJobLabelRevisionAllocator,
    catalog_changed: bool,
    affected_job_ids: tuple[str, ...],
) -> None:
    if not catalog_changed and not affected_job_ids:
        return
    job_list_queries.invalidate_workspace(workspace_id)
    if catalog_changed:
        if job_event_buffer is not None:
            record_job_label_catalog_change(job_event_buffer, workspace_id)
        elif job_event_manager is not None:
            legacy_revision_allocator.broadcast(job_event_manager, workspace_id)
    for job_id in affected_job_ids:
        if job_event_buffer is not None:
            record_job_update(job_db, job_event_buffer, job_id, workspace_id)
        elif job_event_manager is not None:
            broadcast_job_update(job_db, job_event_manager, job_id)


class JobLabelCatalogService:
    def __init__(
        self,
        job_db: JobQueries,
        job_list_queries: JobListQueryService,
        job_event_manager: Any | None = None,
        job_event_buffer: Any | None = None,
        legacy_revision_allocator: LegacyJobLabelRevisionAllocator | None = None,
    ) -> None:
        if legacy_revision_allocator is None:
            raise ValueError("legacy_revision_allocator is required")
        self.job_db = job_db
        self.job_list_queries = job_list_queries
        self.job_event_manager = job_event_manager
        self.job_event_buffer = job_event_buffer
        self._legacy_revision_allocator = legacy_revision_allocator

    def _publish(
        self,
        workspace_id: str,
        *,
        catalog_changed: bool,
        affected_job_ids: tuple[str, ...],
    ) -> None:
        publish_job_label_effects(
            self.job_db,
            self.job_list_queries,
            self.job_event_manager,
            self.job_event_buffer,
            workspace_id,
            legacy_revision_allocator=self._legacy_revision_allocator,
            catalog_changed=catalog_changed,
            affected_job_ids=affected_job_ids,
        )

    def list(self, workspace_id: str) -> dict[str, Any]:
        return self.job_db.list_workspace_job_labels(workspace_id)

    def create(
        self,
        workspace_id: str,
        name: str,
        color: str | None,
        actor: Mapping[str, Any],
    ) -> dict[str, Any]:
        mutation = self.job_db.create_workspace_job_label(workspace_id, name, color, actor)
        self._publish(
            workspace_id,
            catalog_changed=mutation.catalog_changed,
            affected_job_ids=mutation.affected_job_ids,
        )
        if mutation.label is None:  # pragma: no cover - create always returns the new record
            raise RuntimeError("label mutation returned no record")
        return mutation.label

    def update(
        self,
        workspace_id: str,
        label_id: str,
        name: str | None,
        color: str | None,
        actor: Mapping[str, Any],
    ) -> dict[str, Any]:
        mutation = self.job_db.update_workspace_job_label(
            workspace_id, label_id, name, color, actor
        )
        self._publish(
            workspace_id,
            catalog_changed=mutation.catalog_changed,
            affected_job_ids=mutation.affected_job_ids,
        )
        if mutation.label is None:  # pragma: no cover - update returns the current record
            raise RuntimeError("label mutation returned no record")
        return mutation.label

    def delete(
        self,
        workspace_id: str,
        label_id: str,
        actor: Mapping[str, Any],
    ) -> dict[str, Any]:
        mutation = self.job_db.delete_workspace_job_label(workspace_id, label_id, actor)
        self._publish(
            workspace_id,
            catalog_changed=mutation.catalog_changed,
            affected_job_ids=mutation.affected_job_ids,
        )
        return {"id": label_id, "removed_job_count": mutation.removed_job_count}

    def remove_association(
        self,
        workspace_id: str,
        job_id: str,
        label_id: str,
        actor: Mapping[str, Any],
    ) -> dict[str, Any]:
        mutation = self.job_db.remove_workspace_job_label(workspace_id, job_id, label_id, actor)
        self._publish(
            workspace_id,
            catalog_changed=False,
            affected_job_ids=mutation.affected_job_ids,
        )
        return {
            "job_id": job_id,
            "label_id": label_id,
            "removed": mutation.association_changed,
            "label": mutation.label,
        }
