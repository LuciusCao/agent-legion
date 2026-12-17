"""Scoped action intents and independent full-session confirmation routes."""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.exceptions import HTTPException
from pydantic import TypeAdapter

from server.app.auth.dependencies import reject_studio_agent_scope, require_studio_agent_scope
from server.app.auth.studio_agent_workspace_access import current_workspace_role
from server.app.jobs import JobQueries
from server.app.routes.job_http import raise_job_http_error
from server.app.routes.studio_agent_action_request_contracts import (
    StudioAgentAction,
    StudioAgentActionRequestCancel,
    StudioAgentActionRequestConfirm,
    StudioAgentActionRequestCreate,
    StudioAgentActionRequestResponse,
    StudioAgentJobInputSourcesResponse,
    StudioAgentReleaseManifestHistoryResponse,
    StudioAgentReleaseManifestRecord,
    StudioAgentReleasePackageItemsResponse,
    StudioAgentReleasePackageJobsResponse,
    StudioAgentReleasePackageRecord,
    StudioAgentReleasePackagesResponse,
    StudioAgentRunExpansionItemsResponse,
)
from server.app.routes.studio_agent_authoring_reads import (
    create_studio_agent_authoring_reads_router,
)
from server.app.routes.studio_agent_cross_workspace_tools import (
    create_studio_agent_cross_workspace_tools_router,
    require_studio_agent_target_workspace,
)
from server.app.services.input_validation import has_control_characters, is_utf8_encodable
from server.app.services.job_errors import JobServiceError
from server.app.services.job_selection_resolver import EmptyJobSelectionError
from server.app.services.materials import MaterialStorageUnavailableError
from server.app.services.package_shares import (
    PackageShareCopyError,
    PackageSharesService,
    PackageShareStorageUnavailableError,
)
from server.app.services.run_service import RunService
from server.app.services.studio_agent_action_requests import (
    StudioAgentActionRequestForbiddenError,
    StudioAgentActionRequestsService,
)
from server.app.services.studio_agent_release_reads import StudioAgentReleaseReads
from server.app.settings import Settings


def require_studio_agent_target_editor(
    target_workspace_id: str,
    request: Request,
    user: Annotated[dict[str, Any], Depends(require_studio_agent_scope)],
) -> dict[str, Any]:
    if has_control_characters(target_workspace_id) or not is_utf8_encodable(target_workspace_id):
        raise HTTPException(status_code=404, detail="Workspace not found")
    job_db = request.app.state.job_db
    role = current_workspace_role(job_db, target_workspace_id, user)
    if job_db.get_workspace(target_workspace_id) is None or role is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    if role == "viewer":
        raise HTTPException(status_code=403, detail="Insufficient workspace role")
    return user


def _mapped_errors(function: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(function)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            return function(*args, **kwargs)
        except StudioAgentActionRequestForbiddenError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (MaterialStorageUnavailableError, PackageShareStorageUnavailableError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except PackageShareCopyError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except EmptyJobSelectionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except JobServiceError as exc:
            raise_job_http_error(exc)

    return wrapped


def create_studio_agent_action_requests_router(
    job_db: JobQueries,
    settings: Settings,
    job_packages: Any,
    *,
    materials_service: Any | None = None,
    job_event_manager: Any | None = None,
    job_event_buffer: Any | None = None,
) -> APIRouter:
    router = APIRouter()
    reads = APIRouter(dependencies=[Depends(require_studio_agent_target_workspace)])
    writes = APIRouter(dependencies=[Depends(require_studio_agent_target_editor)])
    run_service = (
        RunService(
            job_db,
            settings,
            job_event_manager=job_event_manager,
            job_event_buffer=job_event_buffer,
            materials_service=materials_service,
        )
        if job_db is not None
        else None
    )
    shares = (
        PackageSharesService(
            job_db,
            storage_provider=lambda: materials_service.storage,
            records=getattr(job_packages, "records", None),
        )
        if materials_service is not None
        else None
    )
    actions = StudioAgentActionRequestsService(
        job_db,
        job_packages,
        run_service,
        shares,
        TypeAdapter(StudioAgentAction).validate_python,
        settings,
    )
    release_reads = StudioAgentReleaseReads(job_db, job_packages, run_service)

    @reads.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/release-manifest",
        response_model=StudioAgentReleaseManifestRecord,
    )
    @_mapped_errors
    def get_target_release_manifest(target_workspace_id: str) -> StudioAgentReleaseManifestRecord:
        return StudioAgentReleaseManifestRecord.model_validate(
            release_reads.get_manifest(target_workspace_id)
        )

    @reads.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/release-manifest/revisions",
        response_model=StudioAgentReleaseManifestHistoryResponse,
    )
    @_mapped_errors
    def list_target_release_manifest_revisions(
        target_workspace_id: str,
    ) -> StudioAgentReleaseManifestHistoryResponse:
        return StudioAgentReleaseManifestHistoryResponse.model_validate(
            release_reads.list_manifest_revisions(target_workspace_id)
        )

    @reads.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/packages",
        response_model=StudioAgentReleasePackagesResponse,
    )
    @_mapped_errors
    def list_target_release_packages(
        target_workspace_id: str,
        limit: Annotated[int, Query(ge=1, le=100)] = 10,
    ) -> StudioAgentReleasePackagesResponse:
        return StudioAgentReleasePackagesResponse.model_validate(
            release_reads.list_packages(target_workspace_id, limit=limit)
        )

    @reads.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/packages/{package_id:int}",
        response_model=StudioAgentReleasePackageRecord,
    )
    @_mapped_errors
    def get_target_release_package(
        target_workspace_id: str, package_id: int
    ) -> StudioAgentReleasePackageRecord:
        return StudioAgentReleasePackageRecord.model_validate(
            release_reads.get_package(target_workspace_id, package_id)
        )

    @reads.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/packages/{package_id:int}/jobs",
        response_model=StudioAgentReleasePackageJobsResponse,
    )
    @_mapped_errors
    def list_target_release_package_jobs(
        target_workspace_id: str,
        package_id: int,
        limit: Annotated[int, Query(ge=1, le=1000)] = 500,
        cursor: Annotated[int | None, Query(ge=0)] = None,
    ) -> StudioAgentReleasePackageJobsResponse:
        return StudioAgentReleasePackageJobsResponse.model_validate(
            release_reads.list_package_jobs(
                target_workspace_id, package_id, limit=limit, cursor=cursor
            )
        )

    @reads.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/packages/{package_id:int}/items",
        response_model=StudioAgentReleasePackageItemsResponse,
    )
    @_mapped_errors
    def list_target_release_package_items(
        target_workspace_id: str,
        package_id: int,
        limit: Annotated[int, Query(ge=1, le=1000)] = 500,
        cursor: Annotated[int | None, Query(ge=0)] = None,
    ) -> StudioAgentReleasePackageItemsResponse:
        return StudioAgentReleasePackageItemsResponse.model_validate(
            release_reads.list_package_items(
                target_workspace_id, package_id, limit=limit, cursor=cursor
            )
        )

    @reads.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/runs/{run_id}/items",
        response_model=StudioAgentRunExpansionItemsResponse,
    )
    @_mapped_errors
    def preview_target_run_expansion(
        target_workspace_id: str,
        run_id: str,
        cursor: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> StudioAgentRunExpansionItemsResponse:
        return StudioAgentRunExpansionItemsResponse.model_validate(
            release_reads.preview_expansion(target_workspace_id, run_id, cursor=cursor, limit=limit)
        )

    @reads.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/jobs/{job_id}/input-sources",
        response_model=StudioAgentJobInputSourcesResponse,
    )
    @_mapped_errors
    def get_target_job_input_sources(
        target_workspace_id: str, job_id: str
    ) -> StudioAgentJobInputSourcesResponse:
        return StudioAgentJobInputSourcesResponse.model_validate(
            release_reads.input_sources(target_workspace_id, job_id)
        )

    @writes.post(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/action-requests",
        response_model=StudioAgentActionRequestResponse,
    )
    @_mapped_errors
    def create_target_action_request(
        target_workspace_id: str,
        payload: StudioAgentActionRequestCreate,
        user: Annotated[dict[str, Any], Depends(require_studio_agent_scope)],
    ) -> StudioAgentActionRequestResponse:
        return StudioAgentActionRequestResponse.model_validate(
            {"request": actions.create(target_workspace_id, payload, user)}
        )

    @reads.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/action-requests/{request_id}",
        response_model=StudioAgentActionRequestResponse,
    )
    @_mapped_errors
    def get_target_action_request(
        target_workspace_id: str,
        request_id: str,
        user: Annotated[dict[str, Any], Depends(require_studio_agent_scope)],
    ) -> StudioAgentActionRequestResponse:
        return StudioAgentActionRequestResponse.model_validate(
            {"request": actions.get(target_workspace_id, request_id, user)}
        )

    @router.post(
        "/studio-agent/action-requests/{request_id}/confirm",
        response_model=StudioAgentActionRequestResponse,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    @_mapped_errors
    def confirm_action_request(
        request_id: str,
        payload: StudioAgentActionRequestConfirm,
        user: Annotated[dict[str, Any], Depends(reject_studio_agent_scope)],
    ) -> StudioAgentActionRequestResponse:
        return StudioAgentActionRequestResponse.model_validate(
            {"request": actions.confirm(request_id, payload, user)}
        )

    @router.post(
        "/studio-agent/action-requests/{request_id}/cancel",
        response_model=StudioAgentActionRequestResponse,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    @_mapped_errors
    def cancel_action_request(
        request_id: str,
        payload: StudioAgentActionRequestCancel,
        user: Annotated[dict[str, Any], Depends(reject_studio_agent_scope)],
    ) -> StudioAgentActionRequestResponse:
        return StudioAgentActionRequestResponse.model_validate(
            {"request": actions.cancel(request_id, payload, user)}
        )

    router.include_router(reads)
    router.include_router(writes)
    router.include_router(create_studio_agent_authoring_reads_router(job_db, settings))
    return router


def mount_studio_agent_target_routers(router: APIRouter, deps: Any) -> None:
    router.include_router(
        create_studio_agent_cross_workspace_tools_router(
            deps.job_db, deps.settings, object_store=deps.job_artifact_objects
        )
    )
    router.include_router(
        create_studio_agent_action_requests_router(
            deps.job_db,
            deps.settings,
            deps.job_packages,
            materials_service=deps.materials_service,
            job_event_manager=deps.job_event_manager,
            job_event_buffer=deps.job_event_buffer,
        )
    )
