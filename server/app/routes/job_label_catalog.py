from __future__ import annotations

from fastapi import APIRouter, Depends

from server.app.auth.dependencies import CurrentUser, reject_studio_agent_scope
from server.app.routes.job_label_catalog_contracts import (
    JobLabelAssociationDeleteResponse,
    JobLabelCatalogResponse,
    JobLabelCreateRequest,
    JobLabelDeleteResponse,
    JobLabelPatchRequest,
    JobLabelRecordResponse,
)
from server.app.services.job_label_catalog import JobLabelCatalogService


def create_job_label_catalog_router(job_labels: JobLabelCatalogService) -> APIRouter:
    router = APIRouter()

    @router.get(
        "/workspaces/{workspace_id}/job-labels",
        response_model=JobLabelCatalogResponse,
    )
    def list_job_labels(workspace_id: str) -> JobLabelCatalogResponse:
        return JobLabelCatalogResponse.model_validate(job_labels.list(workspace_id))

    @router.post(
        "/workspaces/{workspace_id}/job-labels",
        response_model=JobLabelRecordResponse,
        status_code=201,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    def create_job_label(
        workspace_id: str,
        payload: JobLabelCreateRequest,
        user: CurrentUser,
    ) -> JobLabelRecordResponse:
        return JobLabelRecordResponse.model_validate(
            job_labels.create(workspace_id, payload.name, payload.color, user)
        )

    @router.patch(
        "/workspaces/{workspace_id}/job-labels/{label_id}",
        response_model=JobLabelRecordResponse,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    def patch_job_label(
        workspace_id: str,
        label_id: str,
        payload: JobLabelPatchRequest,
        user: CurrentUser,
    ) -> JobLabelRecordResponse:
        return JobLabelRecordResponse.model_validate(
            job_labels.update(workspace_id, label_id, payload.name, payload.color, user)
        )

    @router.delete(
        "/workspaces/{workspace_id}/job-labels/{label_id}",
        response_model=JobLabelDeleteResponse,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    def delete_job_label(
        workspace_id: str,
        label_id: str,
        user: CurrentUser,
    ) -> JobLabelDeleteResponse:
        return JobLabelDeleteResponse.model_validate(
            job_labels.delete(workspace_id, label_id, user)
        )

    @router.delete(
        "/workspaces/{workspace_id}/jobs/{job_id}/labels/{label_id}",
        response_model=JobLabelAssociationDeleteResponse,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    def delete_job_label_association(
        workspace_id: str,
        job_id: str,
        label_id: str,
        user: CurrentUser,
    ) -> JobLabelAssociationDeleteResponse:
        return JobLabelAssociationDeleteResponse.model_validate(
            job_labels.remove_association(workspace_id, job_id, label_id, user)
        )

    return router
