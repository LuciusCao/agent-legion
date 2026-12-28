"""Source-package tombstone orchestration with no physical object deletion."""

from __future__ import annotations

from typing import Any

from server.app.jobs.queries.package_lifecycle import PackageSourceLockedError
from server.app.services.job_errors import NotFoundError
from server.app.services.package_lifecycle import package_lifecycle_record
from server.app.services.workspace_package_lifecycle import (
    WorkspacePackageLockedError,
    WorkspacePackageNotFoundError,
)


def delete_source_package(
    service: Any, workspace_id: str, package_id: int, *, requested_by: str
) -> dict[str, Any]:
    with service.builder.package_lock(workspace_id, package_id):
        package = service.job_db.get_workspace_package(workspace_id, package_id)
        if package is not None and package["locked"]:
            raise WorkspacePackageLockedError("Package is locked")
        package_path = None
        if package is not None:
            package, package_path = service._resolve_workspace_package_path(
                workspace_id, package_id
            )
        try:
            operation = service.job_db.delete_workspace_package(
                workspace_id, package_id, requested_by=requested_by
            )
        except PackageSourceLockedError:
            raise WorkspacePackageLockedError("Package is locked") from None
        except NotFoundError:
            raise WorkspacePackageNotFoundError(f"Package {package_id} not found") from None
        if package is not None and package.get("kind") != "immutable" and package_path is not None:
            package_path.unlink(missing_ok=True)
        service.builder._discard_zip_unlocked(workspace_id, package_id)
        return package_lifecycle_record(operation)


def get_source_package_lifecycle_operation(
    service: Any, workspace_id: str, package_id: int, operation_id: str
) -> dict[str, Any]:
    operation = service.job_db.get_package_lifecycle_operation(
        workspace_id, package_id, operation_id
    )
    if operation is None or operation["kind"] != "source_tombstone":
        raise WorkspacePackageNotFoundError("Package lifecycle operation not found")
    return package_lifecycle_record(operation)
