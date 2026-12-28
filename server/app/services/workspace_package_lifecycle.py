from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from server.app.jobs import JobQueries
from server.app.services import package_identity
from server.app.services.workspace_package_artifacts import resolve_immutable_download
from server.app.services.workspace_package_contracts import (
    WorkspacePackageLifecycleError,
    WorkspacePackageNotReadyError,  # noqa: F401
)
from server.app.settings import Settings
from server.app.storage_paths import resolve_data_path

WorkspacePackageNotFoundError = package_identity.WorkspacePackageNotFoundError


class WorkspacePackageLockedError(WorkspacePackageLifecycleError):
    pass


class WorkspacePackageLifecycleMixin:
    job_db: JobQueries
    settings: Settings
    builder: Any

    def _resolve_workspace_package_path(
        self, workspace_id: str, package_id: int
    ) -> tuple[dict[str, Any], Path | None]:
        package = self.job_db.get_workspace_package(workspace_id, package_id)
        if package is None:
            raise WorkspacePackageNotFoundError(f"Package {package_id} not found")
        if not package.get("path"):
            return package, None
        package_path = resolve_data_path(
            package["path"], self.settings.data_dir, allow_missing=True
        )
        packages_dir = self.settings.packages_dir / f"workspace-{workspace_id}"
        if not package_path.is_relative_to(packages_dir.resolve()):
            raise WorkspacePackageNotFoundError("Package path escapes workspace root")
        return package, package_path

    @staticmethod
    def _require_legacy_file(package: dict[str, Any], package_path: Path | None) -> None:
        if package.get("kind") != "immutable" and (
            package_path is None or not package_path.exists()
        ):
            raise WorkspacePackageNotFoundError("Package file missing")

    def update_workspace_package(
        self, workspace_id: str, package_id: int, **kwargs: Any
    ) -> dict[str, Any]:
        return package_identity.update_package_identity(self, workspace_id, package_id, **kwargs)

    def rename_workspace_package(self, workspace_id: str, package_id: int, name: str) -> None:
        self.update_workspace_package(workspace_id, package_id, name=name)

    def lock_workspace_package(self, workspace_id: str, package_id: int, locked: bool) -> None:
        self.update_workspace_package(workspace_id, package_id, locked=locked)

    def delete_workspace_package(
        self, workspace_id: str, package_id: int, *, requested_by: str = "system"
    ) -> dict[str, Any]:
        from server.app.services.package_source_lifecycle import delete_source_package

        return delete_source_package(self, workspace_id, package_id, requested_by=requested_by)

    def get_package_lifecycle_operation(
        self, workspace_id: str, package_id: int, operation_id: str
    ) -> dict[str, Any]:
        from server.app.services.package_source_lifecycle import (
            get_source_package_lifecycle_operation,
        )

        return get_source_package_lifecycle_operation(self, workspace_id, package_id, operation_id)

    def resolve_workspace_package_download(
        self, workspace_id: str, package_id: int
    ) -> tuple[dict[str, Any], Path]:
        package, package_path = self._resolve_workspace_package_path(workspace_id, package_id)
        if package.get("kind") != "immutable":
            self._require_legacy_file(package, package_path)
            return package, cast(Path, package_path)
        return resolve_immutable_download(
            cast(Any, self), workspace_id, package_id, package, package_path
        )
