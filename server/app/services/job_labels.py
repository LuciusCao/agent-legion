from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from server.app.events.buffer import JobEventBuffer
from server.app.jobs import JobQueries
from server.app.services.job_label_catalog import publish_job_label_effects
from server.app.services.job_list_queries import JobListQueryService


class JobLabelService:
    def __init__(
        self,
        job_db: JobQueries,
        job_list_queries: JobListQueryService,
        job_event_manager: Any | None = None,
        job_event_buffer: Any | None = None,
    ) -> None:
        self.job_db = job_db
        self.job_list_queries = job_list_queries
        self.job_event_manager = job_event_manager
        self.job_event_buffer = job_event_buffer
        self._legacy_event_buffer = JobEventBuffer(db_path=job_db)

    def batch_add_label(
        self,
        workspace_id: str,
        job_ids: list[str],
        label: str | None = None,
        *,
        label_id: str | None = None,
        color: str | None = None,
        actor: Mapping[str, Any],
    ) -> dict[str, Any]:
        mutation = self.job_db.add_job_labels_authorized(
            workspace_id,
            job_ids,
            label=label,
            label_id=label_id,
            color=color,
            actor=actor,
        )
        publish_job_label_effects(
            self.job_db,
            self.job_list_queries,
            self.job_event_manager,
            self.job_event_buffer,
            workspace_id,
            legacy_event_buffer=self._legacy_event_buffer,
            catalog_changed=mutation.catalog_changed,
            affected_job_ids=mutation.changed_job_ids,
        )
        return {
            "label": mutation.label,
            "label_id": mutation.label_id,
            "selected_count": mutation.selected_count,
            "added_count": mutation.added_count,
            "existing_count": mutation.existing_count,
        }
