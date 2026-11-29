"""Read-only expansion preview and job input-source routes (#1565)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from server.app.auth.api_scope_surface import API_SCOPE_INTAKE_TAG
from server.app.routes.run_expansion_contracts import (
    JobInputSourcesResponse,
    RunExpansionItemsResponse,
    RunExpansionRuntimeResponse,
)
from server.app.services.run_expansion import RunExpansionService
from server.app.services.run_service import RunService


def register_run_expansion_routes(router: APIRouter, service: RunService) -> None:
    @router.get(
        "/workspaces/{workspace_id}/runs/{run_id}/items",
        response_model=RunExpansionItemsResponse,
        tags=[API_SCOPE_INTAKE_TAG],
    )
    def preview_run_expansion_items(
        workspace_id: str,
        run_id: str,
        cursor: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> RunExpansionItemsResponse:
        return RunExpansionItemsResponse(
            **RunExpansionService(service).preview(workspace_id, run_id, cursor=cursor, limit=limit)
        )

    @router.get(
        "/workspaces/{workspace_id}/jobs/{job_id}/input-sources",
        response_model=JobInputSourcesResponse,
        tags=[API_SCOPE_INTAKE_TAG],
    )
    def get_job_input_sources(workspace_id: str, job_id: str) -> JobInputSourcesResponse:
        return JobInputSourcesResponse(
            **RunExpansionService(service).input_sources(workspace_id, job_id)
        )

    @router.get(
        "/workspaces/{workspace_id}/run-expansion",
        response_model=RunExpansionRuntimeResponse,
    )
    def get_run_expansion_runtime(workspace_id: str) -> RunExpansionRuntimeResponse:
        return RunExpansionRuntimeResponse(
            **RunExpansionService(service).runtime_declaration(workspace_id)
        )
