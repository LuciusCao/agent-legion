from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from server.app.jobs import JobQueries
from server.app.settings import Settings
from server.app.storage_paths import resolve_data_path


class WorkspacePackageLifecycleError(Exception):
    pass


class WorkspacePackageLockedError(WorkspacePackageLifecycleError):
    pass


class WorkspacePackageNotFoundError(WorkspacePackageLifecycleError):
    pass


class WorkspacePackageNotReadyError(WorkspacePackageLifecycleError):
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

    def rename_workspace_package(self, workspace_id: str, package_id: int, name: str) -> None:
        package, package_path = self._resolve_workspace_package_path(workspace_id, package_id)
        self._require_legacy_file(package, package_path)
        self.job_db.update_workspace_package_name(workspace_id, package_id, name)

    def lock_workspace_package(self, workspace_id: str, package_id: int, locked: bool) -> None:
        package, package_path = self._resolve_workspace_package_path(workspace_id, package_id)
        self._require_legacy_file(package, package_path)
        self.job_db.update_workspace_package_locked(workspace_id, package_id, 1 if locked else 0)

    def delete_workspace_package(self, workspace_id: str, package_id: int) -> None:
        with self.builder.package_lock(workspace_id, package_id):
            package, package_path = self._resolve_workspace_package_path(workspace_id, package_id)
            if package["locked"]:
                raise WorkspacePackageLockedError("Package is locked")
            keys = self.job_db.release_package_storage_keys(package_id)
            self.job_db.delete_workspace_package(workspace_id, package_id)
            if package.get("kind") != "immutable" and package_path is not None:
                package_path.unlink(missing_ok=True)
            self.builder._discard_zip_unlocked(workspace_id, package_id)
            self.builder.objects.delete_package_objects(keys)

    def resolve_workspace_package_download(
        self, workspace_id: str, package_id: int
    ) -> tuple[dict[str, Any], Path]:
        package, package_path = self._resolve_workspace_package_path(workspace_id, package_id)
        if package.get("kind") != "immutable":
            self._require_legacy_file(package, package_path)
            return package, cast(Path, package_path)
        if package["status"] not in {"ready", "ready_with_failures"}:
            raise WorkspacePackageNotReadyError("Package is not ready for download")
        if package_path is not None and package_path.exists():
            return package, package_path
        return package, self.builder.rebuild_download(workspace_id, package_id)
