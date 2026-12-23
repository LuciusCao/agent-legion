"""Cross-workspace package Share and target-material provenance API (#1548)."""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request

from server.app.auth.dependencies import reject_studio_agent_scope
from server.app.auth.workspace_access import (
    require_additional_workspace_editor,
    require_workspace_access,
    require_workspace_read_access,
)
from server.app.routes.deps import RouterDeps
from server.app.routes.job_http import raise_job_http_error
from server.app.routes.package_share_contracts import (
    MaterialProvenanceResponse,
    PackageShareCreateRequest,
    PackageShareResponse,
)
from server.app.routes.package_share_lifecycle import create_package_share_lifecycle_router
from server.app.services.job_errors import JobServiceError
from server.app.services.package_shares import (
    PackageShareCopyError,
    PackageSharesService,
    PackageShareStorageUnavailableError,
)


def _mapped_errors(function: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(function)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            return function(*args, **kwargs)
        except PackageShareStorageUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except PackageShareCopyError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except JobServiceError as exc:
            raise_job_http_error(exc)

    return wrapped


def create_package_shares_router(deps: RouterDeps) -> APIRouter:
    """Mount outside secured(): source-read and target-write replace source-write."""
    materials_service = deps.materials_service
    if materials_service is None:
        raise ValueError("package shares require a materials service")
    service = PackageSharesService(
        deps.job_db,
        storage_provider=lambda: materials_service.storage,
        records=getattr(deps.job_packages, "records", None),
    )
    router = APIRouter(tags=["package-shares"])

    @router.post(
        "/workspaces/{workspace_id}/packages/{package_id:int}/shares",
        response_model=PackageShareResponse,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    @_mapped_errors
    def share_package(
        workspace_id: str,
        package_id: int,
        payload: PackageShareCreateRequest,
        request: Request,
        user: Annotated[dict[str, Any], Depends(require_workspace_read_access)],
    ) -> PackageShareResponse:
        require_additional_workspace_editor(payload.target_workspace_id, request, user)
        result = service.share(
            workspace_id,
            package_id,
            target_workspace_id=payload.target_workspace_id,
            idempotency_key=payload.idempotency_key,
            created_by=f"user:{user['id']}",
        )
        return PackageShareResponse.model_validate({"share": result})

    @router.get(
        "/workspaces/{workspace_id}/packages/{package_id:int}/shares/{share_id}",
        response_model=PackageShareResponse,
    )
    @_mapped_errors
    def get_package_share(
        workspace_id: str,
        package_id: int,
        share_id: str,
        _user: Annotated[dict[str, Any], Depends(require_workspace_access)],
    ) -> PackageShareResponse:
        result = service.get(workspace_id, package_id, share_id)
        return PackageShareResponse.model_validate({"share": result})

    @router.get(
        "/workspaces/{workspace_id}/materials/{material_id}/package-share-provenance",
        response_model=MaterialProvenanceResponse,
    )
    @_mapped_errors
    def get_material_package_share_provenance(
        workspace_id: str,
        material_id: str,
        _user: Annotated[dict[str, Any], Depends(require_workspace_access)],
    ) -> MaterialProvenanceResponse:
        return MaterialProvenanceResponse.model_validate(
            {"provenances": service.provenance(workspace_id, material_id)}
        )

    router.include_router(create_package_share_lifecycle_router(deps.job_db))
    return router
