from __future__ import annotations

from typing import Any

from server.app.events.aggregator import broadcast_job_update, record_job_update
from server.app.jobs import JobQueries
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

    def batch_add_label(
        self,
        workspace_id: str,
        job_ids: list[str],
        label: str,
    ) -> dict[str, Any]:
        mutation = self.job_db.add_job_labels(workspace_id, job_ids, label)
        if mutation.inserted_job_ids:
            self.job_list_queries.invalidate_workspace(workspace_id)
            for job_id in mutation.inserted_job_ids:
                if self.job_event_buffer is not None:
                    record_job_update(self.job_db, self.job_event_buffer, job_id, workspace_id)
                elif self.job_event_manager is not None:
                    broadcast_job_update(self.job_db, self.job_event_manager, job_id)
        return {
            "label": mutation.label,
            "selected_count": mutation.selected_count,
            "added_count": mutation.added_count,
            "existing_count": mutation.existing_count,
        }
