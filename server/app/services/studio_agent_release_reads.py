"""Allowlisted, side-effect-free release and expansion reads for Studio Agent."""

from __future__ import annotations

from typing import Any

from server.app.services import job_artifact_names
from server.app.services.job_errors import NotFoundError
from server.app.services.run_expansion import RunExpansionService
from server.app.services.studio_agent_cross_workspace_reads import has_control_characters
from server.app.services.workspace_package_lifecycle import WorkspacePackageNotFoundError

_PACKAGE_FIELDS = (
    "id",
    "workspace_id",
    "name",
    "kind",
    "status",
    "video_count",
    "size_bytes",
    "created_at",
    "updated_at",
    "finished_at",
    "created_by",
    "release_manifest_revision",
    "release_manifest_hash",
    "package_manifest_hash",
    "succeeded_count",
    "failed_count",
    "error_message",
    "shareable",
)


class StudioAgentReleaseReads:
    def __init__(self, job_db: Any, job_packages: Any, run_service: Any) -> None:
        self._job_db = job_db
        self._job_packages = job_packages
        self._run_service = run_service

    def get_manifest(self, workspace_id: str) -> dict[str, Any]:
        from server.app.services.workspace_release_manifests import WorkspaceReleaseManifestsService

        return WorkspaceReleaseManifestsService(self._job_db).get_current(workspace_id)

    def list_manifest_revisions(self, workspace_id: str) -> dict[str, Any]:
        from server.app.services.workspace_release_manifests import WorkspaceReleaseManifestsService

        return {
            "revisions": WorkspaceReleaseManifestsService(self._job_db).list_revisions(workspace_id)
        }

    def get_package(self, workspace_id: str, package_id: int) -> dict[str, Any]:
        package = self._job_db.get_workspace_package(workspace_id, package_id)
        if package is None:
            raise NotFoundError("Package not found")
        record = self._job_packages.release_package_record(package)
        return {field: record.get(field) for field in _PACKAGE_FIELDS}

    def list_packages(self, workspace_id: str, *, limit: int) -> dict[str, Any]:
        packages = []
        for package in self._job_db.list_workspace_packages(workspace_id, limit=limit):
            record = self._job_packages.release_package_record(package)
            packages.append({field: record.get(field) for field in _PACKAGE_FIELDS})
        return {"packages": packages}

    def list_package_jobs(
        self, workspace_id: str, package_id: int, *, limit: int, cursor: int | None
    ) -> dict[str, Any]:
        try:
            return dict(
                self._job_packages.release_jobs_page(
                    workspace_id, package_id, limit=limit, after_seq=cursor
                )
            )
        except WorkspacePackageNotFoundError:
            raise NotFoundError("Package not found") from None

    def list_package_items(
        self, workspace_id: str, package_id: int, *, limit: int, cursor: int | None
    ) -> dict[str, Any]:
        try:
            return dict(
                self._job_packages.release_items_page(
                    workspace_id, package_id, limit=limit, after_seq=cursor
                )
            )
        except WorkspacePackageNotFoundError:
            raise NotFoundError("Package not found") from None

    def preview_expansion(
        self, workspace_id: str, run_id: str, *, cursor: int, limit: int
    ) -> dict[str, Any]:
        if has_control_characters(run_id):
            raise NotFoundError("Run expansion not found")
        return RunExpansionService(self._run_service).preview(
            workspace_id, run_id, cursor=cursor, limit=limit
        )

    def input_sources(self, workspace_id: str, job_id: str) -> dict[str, Any]:
        if (
            not job_artifact_names.is_plausible_job_id(job_id)
            or self._job_db.get_job_workspace(job_id) != workspace_id
        ):
            raise NotFoundError("Job not found")
        return RunExpansionService(self._run_service).input_sources(workspace_id, job_id)
