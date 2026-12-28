"""Target package deletion and sanitized lifecycle receipts (#1664)."""

from __future__ import annotations

import hashlib
from typing import Any

from server.app.auth.studio_agent_workspace_access import current_workspace_role
from server.app.db.rowmap import iso_optional
from server.app.jobs.queries.package_lifecycle import create_target_delete_operation
from server.app.services.input_validation import has_control_characters
from server.app.services.job_errors import ForbiddenError, InvalidOperationError, NotFoundError

_ROLE_RANK = {"viewer": 1, "editor": 2, "admin": 3}


def package_lifecycle_record(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "kind": str(row["kind"]),
        "status": str(row["status"]),
        "source_workspace_id": str(row["source_workspace_id"]),
        "source_package_id": int(row["source_package_id"]),
        "target_workspace_id": str(row["target_workspace_id"]),
        "target_id": str(row["target_id"]) if row["target_id"] else None,
        "requested_by": str(row["requested_by"]),
        "expected_generation": int(row["expected_generation"]),
        "released_count": int(row["released_count"]),
        "pending_count": int(row["pending_count"]),
        "failed_count": int(row["failed_count"]),
        "created_at": iso_optional(row["created_at"]),
        "updated_at": iso_optional(row["updated_at"]),
        "resolved_at": iso_optional(row["resolved_at"]),
        "releases": [
            {
                "key_hash": hashlib.sha256(str(release["storage_key"]).encode("utf-8")).hexdigest(),
                "owner_kind": str(release["owner_kind"]),
                "owned": bool(release["owned"]),
                "status": str(release["status"]),
                "attempt_count": int(release["attempt_count"]),
                "error_code": str(release["error_code"]),
                "error_message": str(release["error_message"]),
                "created_at": iso_optional(release["created_at"]),
                "updated_at": iso_optional(release["updated_at"]),
                "released_at": iso_optional(release["released_at"]),
            }
            for release in row["releases"]
        ],
    }


class PackageLifecycleService:
    def __init__(self, job_db: Any) -> None:
        self._job_db = job_db

    def _role(self, workspace_id: str, user: dict[str, Any], minimum: str) -> None:
        if has_control_characters(workspace_id) or self._job_db.get_workspace(workspace_id) is None:
            raise NotFoundError("Workspace not found")
        role = current_workspace_role(self._job_db, workspace_id, user)
        if role is None:
            raise NotFoundError("Workspace not found")
        if _ROLE_RANK.get(role, 0) < _ROLE_RANK[minimum]:
            raise ForbiddenError("Insufficient workspace role")

    @staticmethod
    def _key(value: str) -> str:
        key = value.strip()
        if not key or has_control_characters(key):
            raise InvalidOperationError("idempotency_key is required without control characters")
        return key

    def delete_target(
        self,
        source_workspace_id: str,
        source_package_id: int,
        target_workspace_id: str,
        *,
        expected_generation: int,
        idempotency_key: str,
        user: dict[str, Any],
    ) -> dict[str, Any]:
        self._role(target_workspace_id, user, "editor")
        if has_control_characters(source_workspace_id):
            raise NotFoundError("Package share target not found")
        operation_id = create_target_delete_operation(
            self._job_db,
            source_workspace_id,
            source_package_id,
            target_workspace_id,
            expected_generation=expected_generation,
            requested_by=str(user["id"]),
            idempotency_key=self._key(idempotency_key),
        )
        return package_lifecycle_record(
            self._job_db.release_package_lifecycle_operation(operation_id)
        )

    def get_target_operation(
        self,
        source_workspace_id: str,
        source_package_id: int,
        operation_id: str,
        user: dict[str, Any],
    ) -> dict[str, Any]:
        if has_control_characters(operation_id):
            raise NotFoundError("Package lifecycle operation not found")
        row = self._job_db.get_package_lifecycle_operation(
            source_workspace_id, source_package_id, operation_id
        )
        if row is None or str(row["kind"]) != "target_delete":
            raise NotFoundError("Package lifecycle operation not found")
        self._role(str(row["target_workspace_id"]), user, "viewer")
        return package_lifecycle_record(row)
