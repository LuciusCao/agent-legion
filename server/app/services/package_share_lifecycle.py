"""Full-session package-target management and revoke confirmations (#1664)."""

from __future__ import annotations

import json
from typing import Any

from server.app.auth.studio_agent_workspace_access import current_workspace_role
from server.app.db.rowmap import iso_optional
from server.app.jobs.queries.package_share_lifecycle import PackageShareLifecycleQueries
from server.app.jobs.queries.package_share_run_pins import execution_job_namespace
from server.app.services.input_validation import has_control_characters
from server.app.services.job_errors import (
    ConflictError,
    ForbiddenError,
    InvalidOperationError,
    NotFoundError,
)
from server.app.services.package_shares.identity import canonical_run_item_inputs

_ROLE_RANK = {"viewer": 1, "editor": 2, "admin": 3}


class PackageShareLifecycleService:
    def __init__(self, job_db: Any) -> None:
        self._job_db = job_db
        self._queries = PackageShareLifecycleQueries(job_db)

    def _role(self, workspace_id: str, user: dict[str, Any], minimum: str) -> None:
        if has_control_characters(workspace_id) or self._job_db.get_workspace(workspace_id) is None:
            raise NotFoundError("Workspace not found")
        role = current_workspace_role(self._job_db, workspace_id, user)
        if role is None:
            raise NotFoundError("Workspace not found")
        if _ROLE_RANK.get(role, 0) < _ROLE_RANK[minimum]:
            raise ForbiddenError("Insufficient workspace role")

    @staticmethod
    def _target_record(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "source_package_id": int(row["source_package_id"]),
            "target_workspace_id": str(row["workspace_id"]),
            "package_manifest_hash": str(row["package_manifest_hash"]),
            "latest_available": bool(row["latest_available"]),
            "status": str(row["status"]),
            "generation": int(row["generation"]),
            "latest_share_id": str(row["latest_share_id"]) if row["latest_share_id"] else None,
            "latest_share_status": (
                str(row["latest_share_status"]) if row["latest_share_status"] else None
            ),
            "latest_share_generation": (
                int(row["latest_share_generation"])
                if row["latest_share_generation"] is not None
                else None
            ),
            "created_at": iso_optional(row["created_at"]),
            "updated_at": iso_optional(row["updated_at"]),
            "revoked_by": str(row["revoked_by"] or "") or None,
            "revoked_at": iso_optional(row["revoked_at"]),
        }

    @staticmethod
    def _operation_record(
        row: dict[str, Any], confirmation_key: str | None = None
    ) -> dict[str, Any]:
        result = (
            json.loads(str(row["result_json"] or "{}"))
            if str(row["status"]) == "confirmed"
            else None
        )
        return {
            "id": str(row["id"]),
            "target_id": str(row["target_id"]),
            "kind": str(row["kind"]),
            "status": str(row["status"]),
            "version": int(row["version"]),
            "requested_by": str(row["requested_by"]),
            "confirmed_by": str(row["confirmed_by"]) or None,
            "expected_generation": int(row["expected_generation"]),
            "payload_hash": str(row["payload_hash"]),
            "confirmation_key": (
                confirmation_key
                if confirmation_key is not None and str(row["confirmation_key"]) == confirmation_key
                else None
            ),
            "result": result,
            "created_at": iso_optional(row["created_at"]),
            "expires_at": iso_optional(row["expires_at"]),
            "resolved_at": iso_optional(row["resolved_at"]),
        }

    def list_targets(
        self, source_workspace_id: str, source_package_id: int, user: dict[str, Any]
    ) -> list[dict[str, Any]]:
        self._role(source_workspace_id, user, "viewer")
        rows = self._queries.list_targets(source_workspace_id, source_package_id)
        if (
            not rows
            and self._job_db.get_workspace_package(source_workspace_id, source_package_id) is None
        ):
            raise NotFoundError("Package not found")
        return [self._target_record(row) for row in rows]

    @staticmethod
    def _key(value: str, label: str) -> str:
        key = value.strip()
        if not key or has_control_characters(key):
            raise InvalidOperationError(f"{label} is required without control characters")
        return key

    def create_revoke(
        self,
        source_workspace_id: str,
        source_package_id: int,
        target_workspace_id: str,
        *,
        expected_generation: int,
        idempotency_key: str,
        ttl_seconds: int,
        user: dict[str, Any],
    ) -> dict[str, Any]:
        self._role(source_workspace_id, user, "editor")
        if has_control_characters(target_workspace_id):
            raise NotFoundError("Package share target not found")
        key = self._key(idempotency_key, "idempotency_key")
        row, _created = self._queries.create_revoke_operation(
            source_workspace_id,
            source_package_id,
            target_workspace_id,
            expected_generation=expected_generation,
            requested_by=str(user["id"]),
            idempotency_key=key,
            ttl_seconds=ttl_seconds,
        )
        return self._operation_record(row)

    def get_operation(
        self,
        source_workspace_id: str,
        source_package_id: int,
        operation_id: str,
        user: dict[str, Any],
    ) -> dict[str, Any]:
        self._role(source_workspace_id, user, "viewer")
        if has_control_characters(operation_id):
            raise NotFoundError("Package lifecycle operation not found")
        row = self._queries.get_operation(source_workspace_id, source_package_id, operation_id)
        if row is None or str(row["requested_by"]) != str(user["id"]):
            raise NotFoundError("Package lifecycle operation not found")
        return self._operation_record(row)

    def confirm_revoke(
        self,
        source_workspace_id: str,
        source_package_id: int,
        operation_id: str,
        *,
        expected_payload_hash: str,
        expected_version: int,
        confirmation_key: str,
        user: dict[str, Any],
    ) -> dict[str, Any]:
        self._role(source_workspace_id, user, "editor")
        if has_control_characters(operation_id):
            raise NotFoundError("Package lifecycle operation not found")
        key = self._key(confirmation_key, "confirmation_key")
        outcome, row = self._queries.confirm_revoke(
            source_workspace_id,
            source_package_id,
            operation_id,
            expected_payload_hash=expected_payload_hash,
            expected_version=expected_version,
            confirmation_key=key,
            confirmer=user,
        )
        if outcome == "expired":
            raise ConflictError("Package lifecycle operation expired; request a fresh operation")
        if outcome == "generation_conflict":
            raise ConflictError("Package share target generation changed; refresh before revoke")
        if outcome == "conflict":
            raise ConflictError(
                "Package lifecycle operation cannot be confirmed in its current state"
            )
        return self._operation_record(row, key)


def package_input_freeze(
    job_db: Any, workspace_id: str, items: list[dict[str, Any]]
) -> dict[str, Any]:
    """Read the advisory prequery snapshot; accept re-resolves under locks."""
    result: dict[str, Any] = job_db.current_package_share_pins(
        workspace_id, canonical_run_item_inputs(items)
    )
    return result


def package_acceptance_fields(
    job_db: Any, workspace_id: str, items: list[dict[str, Any]], shared_hash: str
) -> dict[str, Any]:
    """Return prequery fields without confusing candidates with resolved dependencies.

    Every canonical candidate must enter transactional accept, even when this prequery
    finds no active Share. Only the accept-time resolved freeze decides dependencies,
    digest, run id, and the authoritative job namespace.
    """
    freeze = package_input_freeze(job_db, workspace_id, items)
    return {
        "package_inputs": canonical_run_item_inputs(items),
        "job_namespace_hash": execution_job_namespace(shared_hash, str(freeze["pins_hash"])),
    }
