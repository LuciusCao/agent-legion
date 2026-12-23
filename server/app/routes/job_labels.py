from __future__ import annotations

from fastapi import APIRouter, Depends

from server.app.auth.dependencies import reject_studio_agent_scope
from server.app.routes.job_label_contracts import (
    BatchAddJobLabelRequest,
    BatchAddJobLabelResponse,
)
from server.app.services.job_labels import JobLabelService


def create_job_labels_router(job_labels: JobLabelService) -> APIRouter:
    router = APIRouter(dependencies=[Depends(reject_studio_agent_scope)])

    @router.post(
        "/workspaces/{workspace_id}/jobs/batch-add-label",
        response_model=BatchAddJobLabelResponse,
    )
    def batch_add_job_label(
        workspace_id: str,
        payload: BatchAddJobLabelRequest,
    ) -> BatchAddJobLabelResponse:
        return BatchAddJobLabelResponse(
            **job_labels.batch_add_label(workspace_id, payload.job_ids, payload.label)
        )

    return router
