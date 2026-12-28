"""Source-package lifecycle receipt read route (#1664)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from server.app.auth.dependencies import reject_studio_agent_scope
from server.app.auth.workspace_access import require_workspace_access
from server.app.routes.package_history_contracts import WorkspacePackageDeleteResponse
from server.app.routes.package_lifecycle_contracts import PackageLifecycleOperationResponse
from server.app.services.job_packages import (
    WorkspacePackageLockedError,
    WorkspacePackageNotFoundError,
)


def register_package_lifecycle_read_route(router: APIRouter, job_packages: Any) -> None:
    @router.delete(
        "/workspaces/{workspace_id}/packages/{package_id:int}",
        response_model=WorkspacePackageDeleteResponse,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    def delete_workspace_package_route(
        workspace_id: str,
        package_id: int,
        user: Annotated[dict, Depends(require_workspace_access)],
    ) -> WorkspacePackageDeleteResponse:
        try:
            operation = job_packages.delete_workspace_package(
                workspace_id, package_id, requested_by=f"user:{user['id']}"
            )
        except WorkspacePackageNotFoundError:
            raise HTTPException(status_code=404, detail="Package not found") from None
        except WorkspacePackageLockedError:
            raise HTTPException(status_code=400, detail="Package is locked") from None
        return WorkspacePackageDeleteResponse(deleted=True, operation=operation)

    @router.get(
        "/workspaces/{workspace_id}/packages/{package_id:int}/lifecycle-operations/{operation_id}",
        response_model=PackageLifecycleOperationResponse,
    )
    def get_package_lifecycle_operation_route(
        workspace_id: str, package_id: int, operation_id: str
    ) -> PackageLifecycleOperationResponse:
        try:
            operation = job_packages.get_package_lifecycle_operation(
                workspace_id, package_id, operation_id
            )
        except WorkspacePackageNotFoundError:
            raise HTTPException(
                status_code=404, detail="Package lifecycle operation not found"
            ) from None
        return PackageLifecycleOperationResponse.model_validate({"operation": operation})
