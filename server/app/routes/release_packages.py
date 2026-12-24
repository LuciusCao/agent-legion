"""Immutable release-package creation and by-ID API (#120)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse

from server.app.auth.dependencies import reject_studio_agent_scope, require_user
from server.app.jobs import JobQueries
from server.app.routes.job_batch_operations import ACCEPTED_202, accepted_202_response
from server.app.routes.job_http import raise_job_http_error
from server.app.routes.package_contracts import (
    WorkspacePackageRequest,
    WorkspacePackageResponse,
    WorkspacePackageRetryRequest,
)
from server.app.routes.release_package_contracts import (
    ReleasePackageItemsResponse,
    ReleasePackageJobsResponse,
    ReleasePackageRecord,
)
from server.app.services.job_errors import JobServiceError
from server.app.services.job_packages import JobPackageService
from server.app.services.job_selection_resolver import EmptyJobSelectionError
from server.app.services.release_package_objects import ReleasePackageObjectError
from server.app.services.workspace_package_lifecycle import (
    WorkspacePackageNotFoundError,
    WorkspacePackageNotReadyError,
)
from server.app.settings import Settings
from server.app.storage_paths import ManagedPathError, resolve_data_path


def create_release_packages_router(
    job_db: JobQueries, settings: Settings, job_packages: JobPackageService
) -> APIRouter:
    router = APIRouter(tags=["release-packages"])

    def _detail(workspace_id: str, package_id: int) -> ReleasePackageRecord:
        try:
            record = job_packages.get_release_package(workspace_id, package_id)
            if record.get("path"):
                path = resolve_data_path(record["path"], settings.data_dir, allow_missing=True)
                root = settings.packages_dir / f"workspace-{workspace_id}"
                if not path.is_relative_to(root.resolve()):
                    raise ManagedPathError("Package path escapes workspace root")
                record["path"] = str(path)
            return ReleasePackageRecord.model_validate(record)
        except (WorkspacePackageNotFoundError, ManagedPathError):
            raise HTTPException(status_code=404, detail="Package not found") from None

    @router.get(
        "/workspaces/{workspace_id}/packages/{package_id:int}",
        response_model=ReleasePackageRecord,
    )
    def get_workspace_package(workspace_id: str, package_id: int) -> ReleasePackageRecord:
        return _detail(workspace_id, package_id)

    @router.get(
        "/workspaces/{workspace_id}/packages/{package_id:int}/jobs",
        response_model=ReleasePackageJobsResponse,
    )
    def list_release_package_jobs(
        workspace_id: str,
        package_id: int,
        limit: Annotated[int, Query(ge=1, le=1000)] = 500,
        cursor: Annotated[int | None, Query(ge=0)] = None,
    ) -> ReleasePackageJobsResponse:
        try:
            result = job_packages.release_jobs_page(
                workspace_id, package_id, limit=limit, after_seq=cursor
            )
        except WorkspacePackageNotFoundError:
            raise HTTPException(status_code=404, detail="Package not found") from None
        return ReleasePackageJobsResponse.model_validate(result)

    @router.get(
        "/workspaces/{workspace_id}/packages/{package_id:int}/items",
        response_model=ReleasePackageItemsResponse,
    )
    def list_release_package_items(
        workspace_id: str,
        package_id: int,
        limit: Annotated[int, Query(ge=1, le=1000)] = 500,
        cursor: Annotated[int | None, Query(ge=0)] = None,
    ) -> ReleasePackageItemsResponse:
        try:
            result = job_packages.release_items_page(
                workspace_id, package_id, limit=limit, after_seq=cursor
            )
        except WorkspacePackageNotFoundError:
            raise HTTPException(status_code=404, detail="Package not found") from None
        return ReleasePackageItemsResponse.model_validate(result)

    @router.get(
        "/workspaces/{workspace_id}/packages/{package_id:int}/download",
        response_class=FileResponse,
        responses={200: {"content": {"application/zip": {}}}},
    )
    def download_release_package(workspace_id: str, package_id: int) -> FileResponse:
        try:
            package, path = job_packages.resolve_workspace_package_download(
                workspace_id, package_id
            )
        except WorkspacePackageNotFoundError:
            raise HTTPException(status_code=404, detail="Package not found") from None
        except (WorkspacePackageNotReadyError, ReleasePackageObjectError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except JobServiceError as exc:
            raise_job_http_error(exc)
        return FileResponse(
            path, media_type="application/zip", filename=f"release-package-{package['id']}.zip"
        )

    @router.post(
        "/workspaces/{workspace_id}/packages/{package_id:int}/retry",
        response_model=WorkspacePackageResponse,
        responses=ACCEPTED_202,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    def retry_workspace_package(
        workspace_id: str,
        package_id: int,
        request: WorkspacePackageRetryRequest,
        user: Annotated[dict[str, Any], Depends(require_user)],
    ) -> WorkspacePackageResponse | JSONResponse:
        try:
            dispatched = job_packages.retry_package_dispatch(
                workspace_id,
                package_id,
                idempotency_key=request.idempotency_key,
                created_by=f"user:{user['id']}",
            )
        except (JobServiceError, EmptyJobSelectionError) as exc:
            if isinstance(exc, JobServiceError):
                raise_job_http_error(exc)
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if dispatched["operation"] is not None:
            return accepted_202_response(job_db, dispatched["operation"])
        return WorkspacePackageResponse.model_validate(dispatched["result"])

    @router.post(
        "/workspaces/{workspace_id}/jobs/package",
        response_model=WorkspacePackageResponse,
        responses=ACCEPTED_202,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    def package_workspace_jobs(
        workspace_id: str,
        request: WorkspacePackageRequest,
        user: Annotated[dict[str, Any], Depends(require_user)],
    ) -> WorkspacePackageResponse | JSONResponse:
        try:
            dispatched = job_packages.package_dispatch(
                workspace_id,
                job_ids=request.job_ids,
                job_filter=request.resolved_filter(),
                exclude_ids=request.exclude_ids,
                expected_manifest_revision=request.expected_release_manifest_revision,
                expected_manifest_hash=request.expected_release_manifest_hash,
                idempotency_key=request.idempotency_key,
                created_by=f"user:{user['id']}",
                name=request.name,
            )
        except EmptyJobSelectionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        except JobServiceError as exc:
            raise_job_http_error(exc)
        if dispatched["operation"] is not None:
            return accepted_202_response(job_db, dispatched["operation"])
        return WorkspacePackageResponse.model_validate(dispatched["result"])

    return router
