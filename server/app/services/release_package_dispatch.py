"""Sync/async dispatch over one already-frozen package intent (#120)."""

from __future__ import annotations

import uuid
from typing import Any

from server.app.services.job_batch_operations.selection import submit_operation
from server.app.services.job_batch_operations.service import should_enqueue
from server.app.services.release_package_build import ReleasePackageBuildService


class ReleasePackageDispatchService:
    def __init__(self, job_db: Any, builder: ReleasePackageBuildService) -> None:
        self.job_db = job_db
        self.builder = builder

    def dispatch(
        self, workspace_id: str, accepted: dict[str, Any], created_by: str
    ) -> dict[str, Any]:
        package = accepted["package"]
        package_id = int(package["id"])
        operation_id = str(package.get("operation_id") or "")
        if operation_id:
            operation = self.job_db.get_job_batch_operation(operation_id)
            if operation is not None:
                return {"operation": operation, "package": None}
        if should_enqueue(len(accepted["job_ids"])):
            operation_id = uuid.uuid5(
                uuid.NAMESPACE_URL, f"agent-legion:release-package-operation:{package_id}"
            ).hex
            operation = self.job_db.get_job_batch_operation(operation_id)
            if operation is None:
                operation = submit_operation(
                    self.job_db,
                    workspace_id,
                    "package",
                    accepted["job_ids"],
                    {"package_id": package_id},
                    created_by,
                    operation_id=operation_id,
                )
            attached = self.job_db.set_release_package_operation(package_id, operation_id)
            if attached is None:
                operation = self.job_db.get_job_batch_operation(str(package["operation_id"]))
            return {"operation": operation, "package": None}
        return {"operation": None, "package": self.builder.build(workspace_id, package_id)}
