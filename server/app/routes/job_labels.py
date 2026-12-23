from __future__ import annotations

from fastapi import APIRouter, Depends

from server.app.auth.dependencies import CurrentUser, reject_studio_agent_scope
from server.app.routes.job_label_catalog import create_job_label_catalog_router
from server.app.routes.job_label_contracts import (
    BatchAddJobLabelRequest,
    BatchAddJobLabelResponse,
)
from server.app.services.job_label_catalog import JobLabelCatalogService
from server.app.services.job_labels import JobLabelService


def create_job_labels_router(
    job_labels: JobLabelService, label_catalog: JobLabelCatalogService
) -> APIRouter:
    router = APIRouter()

    @router.post(
        "/workspaces/{workspace_id}/jobs/batch-add-label",
        response_model=BatchAddJobLabelResponse,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    def batch_add_job_label(
        workspace_id: str,
        payload: BatchAddJobLabelRequest,
        user: CurrentUser,
    ) -> BatchAddJobLabelResponse:
        return BatchAddJobLabelResponse(
            **job_labels.batch_add_label(
                workspace_id,
                payload.job_ids,
                payload.label,
                label_id=payload.label_id,
                color=payload.color,
                actor=user,
            )
        )

    router.include_router(create_job_label_catalog_router(label_catalog))
    return router
