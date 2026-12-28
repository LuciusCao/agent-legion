from pydantic import BaseModel

from server.app.routes.package_contracts import PackageName
from server.app.routes.package_lifecycle_contracts import PackageLifecycleOperationRecord


class WorkspacePackageUpdate(BaseModel):
    name: PackageName | None = None
    locked: bool | None = None


class WorkspacePackageItemResponse(BaseModel):
    id: int
    kind: str
    name: str
    path: str
    video_count: int
    size_bytes: int
    locked: int
    created_at: str
    workspace_id: str


class WorkspacePackagesResponse(BaseModel):
    packages: list[WorkspacePackageItemResponse]
    next_cursor: str | None = None


class WorkspacePackageDeleteResponse(BaseModel):
    deleted: bool
    operation: PackageLifecycleOperationRecord | None = None


class WorkspacePackageUpdateResponse(BaseModel):
    id: int
    name: str | None = None
    locked: bool | None = None
    updated_at: str | None = None
