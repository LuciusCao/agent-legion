"""Stable package targets, Share target locks and revoke operations (#1664)."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping
from typing import Any

from server.app.db.rowmap import iso_optional
from server.app.services.job_errors import ConflictError, ForbiddenError, NotFoundError


def _canonical(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )


def lock_share_target_tx(
    conn: Any,
    share: Mapping[str, Any],
    *,
    activate: bool,
) -> dict[str, Any]:
    """Serialize Share/revoke on one target and return its current generation."""
    triple = (
        str(share["source_workspace_id"]),
        int(share["source_package_id"]),
        str(share["target_workspace_id"]),
    )
    target = conn.execute(
        """
        select * from package_share_targets
        where source_workspace_id=%s and source_package_id=%s and workspace_id=%s
        for update
        """,
        triple,
    ).fetchone()
    if target is None:
        target_id = uuid.uuid4().hex
        target = conn.execute(
            """
            insert into package_share_targets(
              id, source_workspace_id, source_package_id, workspace_id
            ) values (%s, %s, %s, %s)
            on conflict(source_workspace_id, source_package_id, workspace_id) do nothing
            returning *
            """,
            (target_id, *triple),
        ).fetchone()
        if target is None:
            target = conn.execute(
                """
                select * from package_share_targets
                where source_workspace_id=%s and source_package_id=%s and workspace_id=%s
                for update
                """,
                triple,
            ).fetchone()
    elif activate and str(target["status"]) in {"revoked", "deleted"}:
        target = conn.execute(
            """
            update package_share_targets set status='active', generation=generation+1,
              updated_at=current_timestamp where id=%s returning *
            """,
            (target["id"],),
        ).fetchone()
    if target is None:
        raise RuntimeError("package share target lock did not return a row")
    return dict(target)


def require_share_target_active(target: Mapping[str, Any], share: Mapping[str, Any]) -> None:
    if str(target["status"]) != "active" or (
        share.get("target_generation") is not None
        and int(target["generation"]) != int(share["target_generation"])
    ):
        raise ConflictError("Package share authorization is revoked; create a new Share explicitly")


def operation_payload_hash(target_id: str, expected_generation: int) -> str:
    raw = _canonical(
        {
            "format": "agent-legion-package-share-lifecycle-v1",
            "kind": "revoke",
            "target_id": target_id,
            "expected_generation": int(expected_generation),
        }
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class PackageShareLifecycleQueries:
    def __init__(self, job_db: Any) -> None:
        self._job_db = job_db

    def list_targets(
        self, source_workspace_id: str, source_package_id: int
    ) -> list[dict[str, Any]]:
        with self._job_db.read() as conn:
            rows = conn.execute(
                """
                select t.*, p.package_manifest_hash,
                  p.id=(select id from workspace_packages
                        where workspace_id=%s and kind='immutable'
                          and tombstoned_at is null
                          and status in ('ready', 'ready_with_failures')
                          and package_manifest_hash<>''
                        order by created_at desc, id desc limit 1) as latest_available,
                  (select s.id from package_shares s
                   where s.target_id=t.id order by s.created_at desc, s.id desc limit 1) as latest_share_id,
                  (select s.status from package_shares s
                   where s.target_id=t.id order by s.created_at desc, s.id desc limit 1) as latest_share_status,
                  (select s.generation from package_shares s
                   where s.target_id=t.id order by s.created_at desc, s.id desc limit 1) as latest_share_generation
                from package_share_targets t
                join workspace_packages p on p.workspace_id=t.source_workspace_id
                  and p.id=t.source_package_id
                where t.source_workspace_id=%s and t.source_package_id=%s
                order by t.workspace_id
                """,
                (source_workspace_id, source_workspace_id, source_package_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_operation(
        self, source_workspace_id: str, source_package_id: int, operation_id: str
    ) -> dict[str, Any] | None:
        with self._job_db.write() as conn:
            row = conn.execute(
                """
                select o.* from package_share_lifecycle_operations o
                join package_share_targets t on t.id=o.target_id
                where o.id=%s and t.source_workspace_id=%s and t.source_package_id=%s
                """,
                (operation_id, source_workspace_id, source_package_id),
            ).fetchone()
            if row is not None and str(row["status"]) == "pending":
                expired = conn.execute(
                    """
                    update package_share_lifecycle_operations set status='expired', version=version+1,
                      resolved_at=current_timestamp
                    where id=%s and status='pending' and expires_at <= current_timestamp
                    returning *
                    """,
                    (operation_id,),
                ).fetchone()
                if expired is not None:
                    row = expired
        return dict(row) if row is not None else None

    def create_revoke_operation(
        self,
        source_workspace_id: str,
        source_package_id: int,
        target_workspace_id: str,
        *,
        expected_generation: int,
        requested_by: str,
        idempotency_key: str,
        ttl_seconds: int,
    ) -> tuple[dict[str, Any], bool]:
        with self._job_db.write() as conn:
            target = conn.execute(
                """
                select t.* from package_share_targets t
                join workspace_packages p on p.workspace_id=t.source_workspace_id
                  and p.id=t.source_package_id
                where t.source_workspace_id=%s and t.source_package_id=%s and t.workspace_id=%s
                for share of t
                """,
                (source_workspace_id, source_package_id, target_workspace_id),
            ).fetchone()
            if target is None:
                raise NotFoundError("Package share target not found")
            digest = operation_payload_hash(str(target["id"]), expected_generation)
            conn.execute(
                "select pg_advisory_xact_lock(hashtext('package-share-lifecycle:' || %s))",
                (f"{requested_by}:{target['id']}:revoke",),
            )
            existing = conn.execute(
                """
                select * from package_share_lifecycle_operations
                where requested_by=%s and target_id=%s and kind='revoke' and idempotency_key=%s
                for update
                """,
                (requested_by, target["id"], idempotency_key),
            ).fetchone()
            if existing is not None:
                if str(existing["payload_hash"]) != digest:
                    raise ConflictError(
                        "idempotency_key was already used for a different operation"
                    )
                expired = conn.execute(
                    """
                    update package_share_lifecycle_operations set status='expired', version=version+1,
                      resolved_at=current_timestamp
                    where id=%s and status='pending' and expires_at <= current_timestamp
                    returning *
                    """,
                    (existing["id"],),
                ).fetchone()
                return dict(expired or existing), False
            if int(target["generation"]) != expected_generation:
                raise ConflictError(
                    "Package share target generation changed; refresh before revoke"
                )
            row = conn.execute(
                """
                insert into package_share_lifecycle_operations(
                  id, target_id, kind, requested_by, idempotency_key, expected_generation,
                  payload_hash, status, version, expires_at
                ) values (%s, %s, 'revoke', %s, %s, %s, %s, 'pending', 1,
                  current_timestamp + (%s * interval '1 second')) returning *
                """,
                (
                    uuid.uuid4().hex,
                    target["id"],
                    requested_by,
                    idempotency_key,
                    expected_generation,
                    digest,
                    ttl_seconds,
                ),
            ).fetchone()
        if row is None:  # pragma: no cover - INSERT RETURNING is atomic
            raise RuntimeError("package lifecycle operation insert returned no row")
        return dict(row), True

    def confirm_revoke(
        self,
        source_workspace_id: str,
        source_package_id: int,
        operation_id: str,
        *,
        expected_payload_hash: str,
        expected_version: int,
        confirmation_key: str,
        confirmer: Mapping[str, Any],
    ) -> tuple[str, dict[str, Any]]:
        """Atomically recheck role/TTL/CAS, revoke and append the audit receipt."""
        with self._job_db.write() as conn:
            initial = conn.execute(
                """
                select o.target_id from package_share_lifecycle_operations o
                join package_share_targets t on t.id=o.target_id
                where o.id=%s and t.source_workspace_id=%s and t.source_package_id=%s
                """,
                (operation_id, source_workspace_id, source_package_id),
            ).fetchone()
            if initial is None:
                raise NotFoundError("Package lifecycle operation not found")
            target = conn.execute(
                "select * from package_share_targets where id=%s for update",
                (initial["target_id"],),
            ).fetchone()
            user = conn.execute(
                "select role, disabled_at from users where id=%s for share",
                (str(confirmer["id"]),),
            ).fetchone()
            if user is None:
                raise NotFoundError("User not found")
            if user["disabled_at"] is not None:
                raise ForbiddenError("User is disabled")
            member = conn.execute(
                "select role from workspace_members where workspace_id=%s and user_id=%s for share",
                (source_workspace_id, str(confirmer["id"])),
            ).fetchone()
            is_admin = (
                user is not None and str(user["role"]) == "admin" and user["disabled_at"] is None
            )
            if not is_admin and member is None:
                raise NotFoundError("Package share target not found")
            if not is_admin and str(member["role"]) != "editor":
                raise ForbiddenError("Insufficient workspace role")
            operation = conn.execute(
                "select * from package_share_lifecycle_operations where id=%s for update",
                (operation_id,),
            ).fetchone()
            if (
                operation is None
                or target is None
                or str(operation["requested_by"]) != str(confirmer["id"])
            ):
                raise NotFoundError("Package lifecycle operation not found")
            if str(operation["payload_hash"]) != expected_payload_hash:
                return "conflict", dict(operation)
            if str(operation["status"]) == "confirmed":
                if str(operation["confirmation_key"]) == confirmation_key:
                    return "replayed", dict(operation)
                return "conflict", dict(operation)
            if str(operation["status"]) != "pending":
                return "conflict", dict(operation)
            if operation["expires_at"] is not None:
                expired = conn.execute(
                    """
                    update package_share_lifecycle_operations set status='expired', version=version+1,
                      resolved_at=current_timestamp
                    where id=%s and status='pending' and expires_at <= current_timestamp
                    returning *
                    """,
                    (operation_id,),
                ).fetchone()
                if expired is not None:
                    return "expired", dict(expired)
            if int(operation["version"]) != expected_version:
                return "conflict", dict(operation)
            if int(target["generation"]) != int(operation["expected_generation"]):
                return "generation_conflict", dict(operation)
            changed = str(target["status"]) == "active"
            if changed:
                target = conn.execute(
                    """
                    update package_share_targets set status='revoked', generation=generation+1,
                      revoked_by=%s, revoked_at=current_timestamp, updated_at=current_timestamp
                    where id=%s and generation=%s and status='active' returning *
                    """,
                    (f"user:{confirmer['id']}", target["id"], operation["expected_generation"]),
                ).fetchone()
            result = {
                "changed": changed,
                "target_id": str(target["id"]),
                "generation": int(target["generation"]),
                "status": str(target["status"]),
                "revoked_by": str(target["revoked_by"] or ""),
                "revoked_at": iso_optional(target["revoked_at"]),
            }
            confirmed = conn.execute(
                """
                update package_share_lifecycle_operations set status='confirmed', version=version+1,
                  confirmed_by=%s, confirmation_key=%s, resolved_at=current_timestamp, result_json=%s
                where id=%s and status='pending' and version=%s returning *
                """,
                (
                    str(confirmer["id"]),
                    confirmation_key,
                    json.dumps(result, ensure_ascii=False, sort_keys=True),
                    operation_id,
                    expected_version,
                ),
            ).fetchone()
            if confirmed is None:
                return "conflict", dict(operation)
            return "confirmed", dict(confirmed)
