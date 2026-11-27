"""Release-package history projection and keyset-paged reads (#120)."""

from __future__ import annotations

from typing import Any

from server.app.db.rowmap import iso_optional
from server.app.services.release_package_build import job_result, package_output
from server.app.services.workspace_package_lifecycle import WorkspacePackageNotFoundError


class ReleasePackageRecordService:
    def __init__(self, job_db: Any, builder: Any) -> None:
        self.job_db = job_db
        self.builder = builder

    def _reconcile(self, package: dict[str, Any]) -> dict[str, Any]:
        if package.get("kind") != "immutable" or package["status"] not in {
            "queued",
            "building",
            "ready",
            "ready_with_failures",
        }:
            return package
        operation_id = str(package.get("operation_id") or "")
        if not operation_id:
            return package
        package_id = int(package["id"])
        workspace_id = str(package["workspace_id"])
        with self.builder.package_lock(workspace_id, package_id):
            operation = self.job_db.get_job_batch_operation(operation_id)
            if operation is None or operation["status"] not in {"cancelled", "failed"}:
                return package
            self.job_db.clear_unsuccessful_package_operation_output(operation_id)
            if operation["status"] == "cancelled":
                self.builder.cancel(workspace_id, package_id)
            else:
                self.builder.fail(workspace_id, package_id, str(operation["error_message"] or ""))
        return self.job_db.get_workspace_package(workspace_id, package_id) or package

    def list(self, workspace_id: str, limit: int) -> list[dict[str, Any]]:
        return [
            self._reconcile(package)
            for package in self.job_db.list_workspace_packages(workspace_id, limit=limit)
        ]

    def get(self, workspace_id: str, package_id: int) -> dict[str, Any]:
        package = self.job_db.get_workspace_package(workspace_id, package_id)
        if package is None:
            raise WorkspacePackageNotFoundError(f"Package {package_id} not found")
        return self.record(self._reconcile(package))

    @staticmethod
    def record(package: dict[str, Any]) -> dict[str, Any]:
        immutable = package.get("kind") == "immutable"
        status = str(package["status"]) if immutable else "legacy"
        return {
            "id": int(package["id"]),
            "workspace_id": str(package["workspace_id"]),
            "name": str(package["name"]),
            "path": str(package["path"]),
            "kind": str(package.get("kind") or "legacy"),
            "status": status,
            "video_count": int(package["job_count"]),
            "size_bytes": int(package["size_bytes"]),
            "locked": int(package["locked"]),
            "created_at": iso_optional(package["created_at"]),
            "updated_at": iso_optional(package.get("updated_at")),
            "finished_at": iso_optional(package.get("finished_at")),
            "created_by": str(package.get("created_by") or ""),
            "release_manifest_revision": (
                int(package["release_manifest_revision"]) if immutable else None
            ),
            "release_manifest_hash": str(package["release_manifest_hash"]) if immutable else None,
            "package_manifest_hash": (
                str(package["package_manifest_hash"]) or None if immutable else None
            ),
            "succeeded_count": int(package.get("succeeded_count") or 0) if immutable else None,
            "failed_count": int(package.get("failed_count") or 0) if immutable else None,
            "retry_of_package_id": package.get("retry_of_package_id") if immutable else None,
            "error_message": str(package.get("error_message") or "") if immutable else "",
            "shareable": bool(
                immutable
                and status in {"ready", "ready_with_failures"}
                and package["package_manifest_hash"]
            ),
            **(package_output(package) if immutable else {}),
        }

    def jobs_page(
        self, workspace_id: str, package_id: int, *, limit: int, after_seq: int | None
    ) -> dict[str, Any]:
        package = self.job_db.get_workspace_package(workspace_id, package_id)
        if package is None:
            raise WorkspacePackageNotFoundError(f"Package {package_id} not found")
        if package.get("kind") != "immutable":
            return {"jobs": [], "next_cursor": None}
        rows = self.job_db.list_release_package_jobs_page(
            package_id, limit=limit + 1, after_seq=after_seq
        )
        page = rows[:limit]
        return {
            "jobs": [
                job_result(job)
                | {
                    "seq": int(job["seq"]),
                    "workflow_revision_id": str(job["workflow_revision_id"]),
                    "workflow_definition_hash": str(job["workflow_definition_hash"]),
                }
                for job in page
            ],
            "next_cursor": str(page[-1]["seq"]) if len(rows) > limit and page else None,
        }

    def items_page(
        self, workspace_id: str, package_id: int, *, limit: int, after_seq: int | None
    ) -> dict[str, Any]:
        package = self.job_db.get_workspace_package(workspace_id, package_id)
        if package is None:
            raise WorkspacePackageNotFoundError(f"Package {package_id} not found")
        if package.get("kind") != "immutable":
            return {"items": [], "next_cursor": None}
        rows = self.job_db.list_release_package_items_page(
            package_id, limit=limit + 1, after_seq=after_seq
        )
        page = rows[:limit]
        fields = (
            "id",
            "seq",
            "package_id",
            "job_id",
            "workflow_revision_id",
            "node_key",
            "artifact_name",
            "artifact_version",
            "entry_path",
            "content_hash",
            "size_bytes",
            "status",
            "reason_code",
            "message",
        )
        return {
            "items": [{field: item.get(field) for field in fields} for item in page],
            "next_cursor": str(page[-1]["seq"]) if len(rows) > limit and page else None,
        }
