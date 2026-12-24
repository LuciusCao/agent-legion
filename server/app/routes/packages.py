import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse

from ..auth.dependencies import reject_studio_agent_scope
from ..db.rowmap import iso_optional
from ..jobs import JobQueries
from ..security import validate_package_filename
from ..services.job_errors import InvalidOperationError
from ..services.job_packages import (
    JobPackageService,
    WorkspacePackageLockedError,
    WorkspacePackageNotFoundError,
)
from ..services.package_identity import package_history_item
from ..settings import Settings
from ..storage_paths import resolve_package_file
from .package_clear_packed import register_clear_packed_route
from .package_history_contracts import (
    WorkspacePackageDeleteResponse,
    WorkspacePackagesResponse,
    WorkspacePackageUpdate,
    WorkspacePackageUpdateResponse,
)
from .release_packages import create_release_packages_router


def create_packages_router(
    job_db: JobQueries,
    settings: Settings,
    job_packages: JobPackageService | None = None,
) -> APIRouter:
    if job_packages is None:
        job_packages = JobPackageService(job_db, settings)
    router = APIRouter(tags=["packages"])
    router.include_router(create_release_packages_router(job_db, settings, job_packages))

    @router.get("/workspaces/{workspace_id}/packages", response_model=WorkspacePackagesResponse)
    def list_workspace_packages(
        workspace_id: str,
        q: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 10,
        cursor: Annotated[str | None, Query()] = None,
    ) -> WorkspacePackagesResponse:
        try:
            page = job_packages.list_workspace_package_page(
                workspace_id, limit=limit, q=q or "", cursor=cursor
            )
        except InvalidOperationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        result = [
            item
            for package in page["packages"]
            if (item := package_history_item(package, settings)) is not None
        ]
        return WorkspacePackagesResponse.model_validate(
            {"packages": result, "next_cursor": page["next_cursor"]}
        )

    @router.delete(
        "/workspaces/{workspace_id}/packages/{package_id:int}",
        response_model=WorkspacePackageDeleteResponse,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    def delete_workspace_package_route(
        workspace_id: str, package_id: int
    ) -> WorkspacePackageDeleteResponse:
        try:
            job_packages.delete_workspace_package(workspace_id, package_id)
        except WorkspacePackageNotFoundError:
            raise HTTPException(status_code=404, detail="Package not found") from None
        except WorkspacePackageLockedError:
            raise HTTPException(status_code=400, detail="Package is locked") from None
        return WorkspacePackageDeleteResponse(deleted=True)

    @router.patch(
        "/workspaces/{workspace_id}/packages/{package_id:int}",
        response_model=WorkspacePackageUpdateResponse,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    def update_workspace_package_route(
        workspace_id: str, package_id: int, body: WorkspacePackageUpdate
    ) -> WorkspacePackageUpdateResponse:
        try:
            updated = job_packages.update_workspace_package(
                workspace_id,
                package_id,
                name=body.name,
                locked=body.locked,
            )
        except WorkspacePackageNotFoundError:
            raise HTTPException(status_code=404, detail="Package not found") from None
        except WorkspacePackageLockedError:
            raise HTTPException(status_code=400, detail="Package is locked") from None
        except InvalidOperationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return WorkspacePackageUpdateResponse(
            id=int(updated["id"]),
            name=str(updated["name"]),
            locked=bool(updated["locked"]),
            updated_at=iso_optional(updated["updated_at"]),
        )

    register_clear_packed_route(router, job_db, job_packages)

    @router.get(
        "/workspaces/{workspace_id}/packages/{filename:path}",
        response_class=FileResponse,
        responses={200: {"content": {"application/zip": {}}}},
    )
    def download_workspace_package(workspace_id: str, filename: str) -> FileResponse:
        if re.fullmatch(r"release-package-\d+\.zip", filename):
            raise HTTPException(status_code=404, detail="Package not found")
        packages_dir = settings.packages_dir / f"workspace-{workspace_id}"
        try:
            validate_package_filename(filename)
            package_path = resolve_package_file(packages_dir, filename)
        except (ValueError, RuntimeError):
            raise HTTPException(status_code=404, detail="Package not found") from None
        if not package_path.exists() or not package_path.is_file():
            raise HTTPException(status_code=404, detail="Package not found")
        return FileResponse(package_path, media_type="application/zip", filename=filename)

    return router
