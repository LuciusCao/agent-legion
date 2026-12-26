"""Source package-target management and full-session revoke operations (#1664)."""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Annotated, Any

from fastapi import APIRouter, Depends

from server.app.auth.dependencies import reject_studio_agent_scope
from server.app.auth.workspace_access import require_workspace_access
from server.app.routes.job_http import raise_job_http_error
from server.app.routes.package_share_lifecycle_contracts import (
    PackageShareLifecycleOperationConfirm,
    PackageShareLifecycleOperationResponse,
    PackageShareRevokeOperationCreate,
    PackageShareTargetsResponse,
)
from server.app.services.job_errors import JobServiceError
from server.app.services.package_share_lifecycle import PackageShareLifecycleService


def _mapped_errors(function: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(function)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            return function(*args, **kwargs)
        except JobServiceError as exc:
            raise_job_http_error(exc)

    return wrapped


def create_package_share_lifecycle_router(job_db: Any) -> APIRouter:
    service = PackageShareLifecycleService(job_db)
    router = APIRouter(tags=["package-shares"])

    @router.get(
        "/workspaces/{workspace_id}/packages/{package_id:int}/share-targets",
        response_model=PackageShareTargetsResponse,
    )
    @_mapped_errors
    def list_package_share_targets(
        workspace_id: str,
        package_id: int,
        user: Annotated[dict[str, Any], Depends(require_workspace_access)],
    ) -> PackageShareTargetsResponse:
        return PackageShareTargetsResponse.model_validate(
            {"targets": service.list_targets(workspace_id, package_id, user)}
        )

    @router.post(
        "/workspaces/{workspace_id}/packages/{package_id:int}/share-targets/{target_workspace_id}/revoke-operations",
        response_model=PackageShareLifecycleOperationResponse,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    @_mapped_errors
    def create_package_share_revoke_operation(
        workspace_id: str,
        package_id: int,
        target_workspace_id: str,
        payload: PackageShareRevokeOperationCreate,
        user: Annotated[dict[str, Any], Depends(require_workspace_access)],
    ) -> PackageShareLifecycleOperationResponse:
        operation = service.create_revoke(
            workspace_id,
            package_id,
            target_workspace_id,
            expected_generation=payload.expected_generation,
            idempotency_key=payload.idempotency_key,
            ttl_seconds=payload.ttl_seconds,
            user=user,
        )
        return PackageShareLifecycleOperationResponse.model_validate({"operation": operation})

    @router.get(
        "/workspaces/{workspace_id}/packages/{package_id:int}/share-target-operations/{operation_id}",
        response_model=PackageShareLifecycleOperationResponse,
    )
    @_mapped_errors
    def get_package_share_lifecycle_operation(
        workspace_id: str,
        package_id: int,
        operation_id: str,
        user: Annotated[dict[str, Any], Depends(require_workspace_access)],
    ) -> PackageShareLifecycleOperationResponse:
        operation = service.get_operation(workspace_id, package_id, operation_id, user)
        return PackageShareLifecycleOperationResponse.model_validate({"operation": operation})

    @router.post(
        "/workspaces/{workspace_id}/packages/{package_id:int}/share-target-operations/{operation_id}/confirm",
        response_model=PackageShareLifecycleOperationResponse,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    @_mapped_errors
    def confirm_package_share_revoke_operation(
        workspace_id: str,
        package_id: int,
        operation_id: str,
        payload: PackageShareLifecycleOperationConfirm,
        user: Annotated[dict[str, Any], Depends(require_workspace_access)],
    ) -> PackageShareLifecycleOperationResponse:
        operation = service.confirm_revoke(
            workspace_id,
            package_id,
            operation_id,
            expected_payload_hash=payload.expected_payload_hash,
            expected_version=payload.expected_version,
            confirmation_key=payload.confirmation_key,
            user=user,
        )
        return PackageShareLifecycleOperationResponse.model_validate({"operation": operation})

    from server.app.routes.package_physical_lifecycle import (
        create_package_physical_lifecycle_router,
    )

    router.include_router(create_package_physical_lifecycle_router(job_db))
    return router
