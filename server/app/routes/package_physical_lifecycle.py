"""Target-owned package deletion and physical release receipts (#1664)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from server.app.auth.dependencies import reject_studio_agent_scope, require_user
from server.app.routes.package_lifecycle_contracts import (
    PackageLifecycleOperationResponse,
    PackageTargetDeleteOperationCreate,
)
from server.app.routes.package_share_lifecycle import _mapped_errors
from server.app.services.package_lifecycle import PackageLifecycleService


def create_package_physical_lifecycle_router(job_db: Any) -> APIRouter:
    service = PackageLifecycleService(job_db)
    router = APIRouter(tags=["package-shares"])

    @router.post(
        "/workspaces/{workspace_id}/packages/{package_id:int}/share-targets/{target_workspace_id}/delete-operations",
        response_model=PackageLifecycleOperationResponse,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    @_mapped_errors
    def create_package_share_target_delete_operation(
        workspace_id: str,
        package_id: int,
        target_workspace_id: str,
        payload: PackageTargetDeleteOperationCreate,
        user: Annotated[dict[str, Any], Depends(require_user)],
    ) -> PackageLifecycleOperationResponse:
        operation = service.delete_target(
            workspace_id,
            package_id,
            target_workspace_id,
            expected_generation=payload.expected_generation,
            idempotency_key=payload.idempotency_key,
            user=user,
        )
        return PackageLifecycleOperationResponse.model_validate({"operation": operation})

    @router.get(
        "/workspaces/{workspace_id}/packages/{package_id:int}/share-target-operations/{operation_id}/physical",
        response_model=PackageLifecycleOperationResponse,
    )
    @_mapped_errors
    def get_package_share_target_delete_operation(
        workspace_id: str,
        package_id: int,
        operation_id: str,
        user: Annotated[dict[str, Any], Depends(require_user)],
    ) -> PackageLifecycleOperationResponse:
        operation = service.get_target_operation(workspace_id, package_id, operation_id, user)
        return PackageLifecycleOperationResponse.model_validate({"operation": operation})

    return router
