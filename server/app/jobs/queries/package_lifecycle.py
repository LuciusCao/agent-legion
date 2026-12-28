"""Durable package deletion intents and retryable release batches (#1664)."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from server.app.jobs.queries.connection import ConnectionQueriesMixin
from server.app.jobs.queries.package_lifecycle_releases import (
    refresh_package_lifecycle_receipts_tx,
    release_package_storage_key_tx,
)
from server.app.services.job_errors import ConflictError, NotFoundError

_RELEASE_BATCH_LIMIT = 100
_SOURCE_IDEMPOTENCY_KEY = "source-tombstone-v1"


class PackageSourceLockedError(ConflictError):
    pass


def _payload_hash(
    kind: str,
    source_workspace_id: str,
    source_package_id: int,
    target_workspace_id: str,
    expected_generation: int,
) -> str:
    raw = json.dumps(
        {
            "format": "agent-legion-package-physical-lifecycle-v1",
            "kind": kind,
            "source_workspace_id": source_workspace_id,
            "source_package_id": int(source_package_id),
            "target_workspace_id": target_workspace_id,
            "expected_generation": int(expected_generation),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _operation_tx(conn: Any, operation_id: str) -> dict[str, Any]:
    operation = conn.execute(
        "select * from package_lifecycle_operations where id=%s", (operation_id,)
    ).fetchone()
    if operation is None:
        raise NotFoundError("Package lifecycle operation not found")
    releases = conn.execute(
        """
        select * from package_lifecycle_object_releases
        where operation_id=%s order by storage_key
        """,
        (operation_id,),
    ).fetchall()
    return {**dict(operation), "releases": [dict(row) for row in releases]}


def _insert_operation_tx(
    conn: Any,
    *,
    operation_id: str,
    kind: str,
    source_workspace_id: str,
    source_package_id: int,
    target_workspace_id: str,
    target_id: str | None,
    requested_by: str,
    idempotency_key: str,
    expected_generation: int,
    releases: list[dict[str, Any]],
) -> None:
    digest = _payload_hash(
        kind, source_workspace_id, source_package_id, target_workspace_id, expected_generation
    )
    conn.execute(
        """
        insert into package_lifecycle_operations(
          id, kind, status, source_workspace_id, source_package_id, target_workspace_id,
          target_id, requested_by, idempotency_key, expected_generation, payload_hash,
          pending_count, resolved_at
        ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
          case when %s=0 then current_timestamp else null end)
        """,
        (
            operation_id,
            kind,
            "completed" if not releases else "pending",
            source_workspace_id,
            source_package_id,
            target_workspace_id,
            target_id,
            requested_by,
            idempotency_key,
            expected_generation,
            digest,
            len(releases),
            len(releases),
        ),
    )
    conn.executemany(
        """
        insert into package_lifecycle_object_releases(
          operation_id, storage_key, owner_kind, owner_id, owned
        ) values (%s, %s, %s, %s, %s)
        """,
        [
            (
                operation_id,
                release["storage_key"],
                release["owner_kind"],
                release.get("owner_id", ""),
                release["owned"],
            )
            for release in releases
        ],
    )


def create_source_tombstone(
    job_db: Any, workspace_id: str, package_id: int, *, requested_by: str
) -> str:
    with job_db.write() as conn:
        conn.execute(
            "select pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"package-source-lifecycle:{workspace_id}:{package_id}",),
        )
        existing = conn.execute(
            """
            select id from package_lifecycle_operations
            where source_workspace_id=%s and source_package_id=%s
              and kind='source_tombstone'
            order by created_at, id limit 1
            """,
            (workspace_id, package_id),
        ).fetchone()
        if existing is not None:
            return str(existing["id"])
        package = conn.execute(
            "select * from workspace_packages where workspace_id=%s and id=%s for update",
            (workspace_id, package_id),
        ).fetchone()
        if package is None:
            raise NotFoundError(f"Package {package_id} not found")
        if package["tombstoned_at"] is None and int(package["locked"]):
            raise PackageSourceLockedError("Package is locked")
        operation_id = uuid.uuid4().hex
        releases = [
            {
                "storage_key": str(row["storage_key"]),
                "owner_kind": "release_package_item",
                "owned": True,
            }
            for row in conn.execute(
                """
                select distinct storage_key from release_package_items
                where package_id=%s and storage_key<>'' order by storage_key
                """,
                (package_id,),
            ).fetchall()
        ]
        conn.execute(
            """
            update workspace_packages
            set tombstoned_at=coalesce(tombstoned_at, current_timestamp),
              tombstoned_by=case when tombstoned_at is null then %s else tombstoned_by end,
              status=case when status in ('queued', 'building') then 'cancelled' else status end,
              build_token=case when status in ('queued', 'building') then '' else build_token end,
              build_claimed_at=case
                when status in ('queued', 'building') then null else build_claimed_at end,
              updated_at=current_timestamp
            where workspace_id=%s and id=%s
            """,
            (requested_by, workspace_id, package_id),
        )
        _insert_operation_tx(
            conn,
            operation_id=operation_id,
            kind="source_tombstone",
            source_workspace_id=workspace_id,
            source_package_id=package_id,
            target_workspace_id=workspace_id,
            target_id=None,
            requested_by=requested_by,
            idempotency_key=_SOURCE_IDEMPOTENCY_KEY,
            expected_generation=0,
            releases=releases,
        )
        return operation_id


def create_target_delete_operation(
    job_db: Any,
    source_workspace_id: str,
    source_package_id: int,
    target_workspace_id: str,
    *,
    expected_generation: int,
    requested_by: str,
    idempotency_key: str,
) -> str:
    with job_db.write() as conn:
        conn.execute(
            "select pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (
                "package-target-lifecycle:"
                f"{source_workspace_id}:{source_package_id}:{target_workspace_id}",
            ),
        )
        target = conn.execute(
            """
            select * from package_share_targets
            where source_workspace_id=%s and source_package_id=%s and workspace_id=%s
            for update
            """,
            (source_workspace_id, source_package_id, target_workspace_id),
        ).fetchone()
        if target is None:
            raise NotFoundError("Package share target not found")
        digest = _payload_hash(
            "target_delete",
            source_workspace_id,
            source_package_id,
            target_workspace_id,
            expected_generation,
        )
        existing = conn.execute(
            """
            select * from package_lifecycle_operations
            where requested_by=%s and source_workspace_id=%s and source_package_id=%s
              and target_workspace_id=%s and kind='target_delete' and idempotency_key=%s
            for update
            """,
            (
                requested_by,
                source_workspace_id,
                source_package_id,
                target_workspace_id,
                idempotency_key,
            ),
        ).fetchone()
        if existing is not None:
            if str(existing["payload_hash"]) != digest:
                raise ConflictError("idempotency_key was already used for a different operation")
            return str(existing["id"])
        if int(target["generation"]) != expected_generation or str(target["status"]) == "deleted":
            raise ConflictError("Package share target generation changed; refresh before delete")
        releases = [
            {
                "storage_key": str(row["target_storage_key"]),
                "owner_kind": "material",
                "owner_id": str(row["target_material_id"] or ""),
                "owned": bool(row["owned"]),
            }
            for row in conn.execute(
                """
                select i.target_storage_key, min(i.target_material_id) as target_material_id,
                  bool_or(i.status='ready') as owned
                from package_share_items i
                join package_shares s on s.id=i.share_id
                where s.target_id=%s and s.target_generation<=%s
                  and s.target_workspace_id=%s and i.target_storage_key<>''
                group by i.target_storage_key
                order by i.target_storage_key
                """,
                (target["id"], expected_generation, target_workspace_id),
            ).fetchall()
        ]
        changed = conn.execute(
            """
            update package_share_targets
            set status='deleted', generation=generation+1, deleted_by=%s,
              deleted_at=current_timestamp, updated_at=current_timestamp
            where id=%s and generation=%s and status<>'deleted'
            returning id
            """,
            (requested_by, target["id"], expected_generation),
        ).fetchone()
        if changed is None:
            raise ConflictError("Package share target generation changed; refresh before delete")
        operation_id = uuid.uuid4().hex
        _insert_operation_tx(
            conn,
            operation_id=operation_id,
            kind="target_delete",
            source_workspace_id=source_workspace_id,
            source_package_id=source_package_id,
            target_workspace_id=target_workspace_id,
            target_id=str(target["id"]),
            requested_by=requested_by,
            idempotency_key=idempotency_key,
            expected_generation=expected_generation,
            releases=releases,
        )
        return operation_id


class PackageLifecycleQueriesMixin(ConnectionQueriesMixin):
    def get_package_lifecycle_operation(
        self, source_workspace_id: str, source_package_id: int, operation_id: str
    ) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute(
                """
                select id from package_lifecycle_operations
                where id=%s and source_workspace_id=%s and source_package_id=%s
                """,
                (operation_id, source_workspace_id, source_package_id),
            ).fetchone()
            return _operation_tx(conn, operation_id) if row is not None else None

    def release_package_lifecycle_operation(self, operation_id: str) -> dict[str, Any]:
        with self.read() as conn:
            rows = conn.execute(
                """
                select storage_key from package_lifecycle_object_releases
                where operation_id=%s and status<>'released'
                order by updated_at, storage_key limit %s
                """,
                (operation_id, _RELEASE_BATCH_LIMIT),
            ).fetchall()
        for row in rows:
            key = str(row["storage_key"])
            try:
                with self.write() as conn:
                    release_package_storage_key_tx(conn, key)
            except Exception as exc:
                # #204 broad-except audit: one key spans arbitrary DB driver and root-probe
                # failures. Its transaction has rolled back; persist a bounded public error
                # so the operation reports real failure and a later retry can recover.
                with self.write() as conn:
                    conn.execute(
                        """
                        update package_lifecycle_object_releases
                        set status='failed', attempt_count=attempt_count+1,
                          error_code=%s, error_message=%s, updated_at=current_timestamp
                        where operation_id=%s and storage_key=%s and status<>'released'
                        """,
                        (
                            type(exc).__name__,
                            "Package reference release failed; retry the operation",
                            operation_id,
                            key,
                        ),
                    )
                    refresh_package_lifecycle_receipts_tx(conn, [operation_id])
        with self.read() as conn:
            return _operation_tx(conn, operation_id)
