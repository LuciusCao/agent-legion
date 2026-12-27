"""Fresh, per-key reference release for package physical lifecycle (#1664)."""

from __future__ import annotations

import json
from typing import Any

from server.app.jobs.queries.object_reference_roots import probe_object_reference_roots
from server.app.services.job_errors import ConflictError

_MAX_OWNERS_PER_KEY = 32


def refresh_package_lifecycle_receipts_tx(conn: Any, operation_ids: list[str]) -> None:
    ids = sorted(set(operation_ids))
    if not ids:
        return
    conn.execute(
        "select id from package_lifecycle_operations where id=any(%s) order by id for update",
        (ids,),
    ).fetchall()
    conn.execute(
        """
        update package_lifecycle_operations o
        set released_count=(select count(*) from package_lifecycle_object_releases r
                            where r.operation_id=o.id and r.status='released'),
            pending_count=(select count(*) from package_lifecycle_object_releases r
                           where r.operation_id=o.id and r.status='pending'),
            failed_count=(select count(*) from package_lifecycle_object_releases r
                          where r.operation_id=o.id and r.status='failed'),
            status=case
              when exists(select 1 from package_lifecycle_object_releases r
                          where r.operation_id=o.id and r.status='failed') then 'failed'
              when exists(select 1 from package_lifecycle_object_releases r
                          where r.operation_id=o.id and r.status='pending') then 'pending'
              else 'completed' end,
            resolved_at=case
              when exists(select 1 from package_lifecycle_object_releases r
                          where r.operation_id=o.id and r.status<>'released')
                or not exists(select 1 from package_lifecycle_object_releases r
                              where r.operation_id=o.id) then null
              else current_timestamp end,
            updated_at=current_timestamp
        where o.id=any(%s)
        """,
        (ids,),
    )


def _release_row_tx(
    conn: Any,
    row: dict[str, Any],
    *,
    status: str,
    error_code: str = "",
    error_message: str = "",
) -> None:
    conn.execute(
        """
        update package_lifecycle_object_releases
        set status=%s, attempt_count=attempt_count+1, error_code=%s, error_message=%s,
          released_at=case when %s='released' then current_timestamp else null end,
          updated_at=current_timestamp
        where operation_id=%s and storage_key=%s
        """,
        (
            status,
            error_code,
            error_message,
            status,
            row["operation_id"],
            row["storage_key"],
        ),
    )


def _release_source_tx(conn: Any, row: dict[str, Any], key: str) -> tuple[str, bool]:
    package = conn.execute(
        """
        select tombstoned_at from workspace_packages
        where workspace_id=%s and id=%s for share
        """,
        (row["source_workspace_id"], row["source_package_id"]),
    ).fetchone()
    if package is None or package["tombstoned_at"] is None:
        raise ConflictError("Source package tombstone no longer matches its release operation")
    changed = bool(
        conn.execute(
            """
            update release_package_items set object_released_at=current_timestamp
            where package_id=%s and storage_key=%s and object_released_at is null
            returning id
            """,
            (row["source_package_id"], key),
        ).fetchall()
    )
    if probe_object_reference_roots(conn, [key]):
        return "pending", changed
    return "released", True


def _run_package_pin_referenced_tx(conn: Any, workspace_id: str, kind: str, identity: str) -> bool:
    return (
        conn.execute(
            "select id from runs where workspace_id=%s"
            " and frozen_pins_json::jsonb #> '{package_shares,inputs}' @> %s::jsonb limit 1",
            (workspace_id, json.dumps([{"type": kind, "id": identity}])),
        ).fetchone()
        is not None
    )


def _release_target_bundles_tx(conn: Any, row: dict[str, Any]) -> tuple[bool, bool]:
    bundle_rows = conn.execute(
        """
        select distinct i.target_bundle_id from package_share_items i
        join package_shares s on s.id=i.share_id
        where s.target_id=%s and s.target_generation<=%s and i.target_bundle_id<>''
        order by i.target_bundle_id
        """,
        (row["target_id"], row["expected_generation"]),
    ).fetchall()
    changed = False
    blocked = False
    for bundle_row in bundle_rows:
        bundle_id = str(bundle_row["target_bundle_id"])
        bundle = conn.execute(
            """
            select id from material_bundles
            where id=%s and workspace_id=%s for update
            """,
            (bundle_id, row["target_workspace_id"]),
        ).fetchone()
        if bundle is None:
            continue
        referenced = conn.execute(
            """
            select id from jobs
            where workspace_id=%s and input_json::jsonb->>'type'='bundle'
              and input_json::jsonb->>'bundle_id'=%s limit 1
            """,
            (row["target_workspace_id"], bundle_id),
        ).fetchone()
        run_pin = _run_package_pin_referenced_tx(
            conn, str(row["target_workspace_id"]), "bundle", bundle_id
        )
        copying = conn.execute(
            """
            select id from shared_resource_versions
            where status='copying' and source_type='bundle' and source_id=%s limit 1
            """,
            (bundle_id,),
        ).fetchone()
        other_share = conn.execute(
            """
            select i.id from package_share_items i
            join package_shares s on s.id=i.share_id
            where i.target_bundle_id=%s and i.target_released_at is null
              and i.status in ('ready', 'reused')
              and not (s.target_id=%s and s.target_generation<=%s)
            limit 1
            """,
            (bundle_id, row["target_id"], row["expected_generation"]),
        ).fetchone()
        if not run_pin and referenced is None and copying is None and other_share is None:
            conn.execute("delete from material_bundles where id=%s", (bundle_id,))
            changed = True
        else:
            blocked = True
    return changed, blocked


def _material_referenced_tx(conn: Any, row: dict[str, Any], material_id: str) -> bool:
    workspace_id = str(row["target_workspace_id"])
    if (
        conn.execute(
            """
            select id from jobs
            where workspace_id=%s and input_json::jsonb->>'type'='material'
              and input_json::jsonb->>'material_id'=%s limit 1
            """,
            (workspace_id, material_id),
        ).fetchone()
        is not None
    ):
        return True
    if _run_package_pin_referenced_tx(conn, workspace_id, "material", material_id):
        return True
    if (
        conn.execute(
            "select bundle_id from material_bundle_members where material_id=%s limit 1",
            (material_id,),
        ).fetchone()
        is not None
    ):
        return True
    if (
        conn.execute(
            """
            select f.id from shared_resource_files f
            join shared_resource_versions v on v.id=f.version_id
            where v.status='copying' and f.source_material_id=%s limit 1
            """,
            (material_id,),
        ).fetchone()
        is not None
    ):
        return True
    return (
        conn.execute(
            """
            select i.id from package_share_items i
            join package_shares s on s.id=i.share_id
            where i.target_material_id=%s and i.target_released_at is null
              and (
                i.status in ('ready', 'reused')
                or (s.status='copying' and i.status='pending' and i.generation=s.generation)
              )
              and not (s.target_id=%s and s.target_generation<=%s)
            limit 1
            """,
            (material_id, row["target_id"], row["expected_generation"]),
        ).fetchone()
        is not None
    )


def _release_target_tx(conn: Any, row: dict[str, Any], key: str) -> tuple[str, bool]:
    target = conn.execute(
        """
        select generation from package_share_targets
        where id=%s and source_workspace_id=%s and source_package_id=%s
          and workspace_id=%s for share
        """,
        (
            row["target_id"],
            row["source_workspace_id"],
            row["source_package_id"],
            row["target_workspace_id"],
        ),
    ).fetchone()
    if target is None or int(target["generation"]) <= int(row["expected_generation"]):
        raise ConflictError("Package target generation no longer matches its delete operation")
    changed, bundle_pending = _release_target_bundles_tx(conn, row)
    changed = (
        bool(
            conn.execute(
                """
            update package_share_items i set target_released_at=current_timestamp
            from package_shares s
            where s.id=i.share_id and s.target_id=%s and s.target_generation<=%s
              and s.target_workspace_id=%s and i.target_storage_key=%s
              and i.target_released_at is null
            returning i.id
            """,
                (row["target_id"], row["expected_generation"], row["target_workspace_id"], key),
            ).fetchall()
        )
        or changed
    )
    if bundle_pending and not row["owned"]:
        return "pending", changed
    if not row["owned"]:
        return "released", True
    material_id = str(row["owner_id"])
    material = conn.execute(
        "select id from materials where id=%s and workspace_id=%s for update",
        (material_id, row["target_workspace_id"]),
    ).fetchone()
    if material is not None:
        if _material_referenced_tx(conn, row, material_id):
            return "pending", changed
        if probe_object_reference_roots(conn, [key], (material_id,)):
            return "pending", changed
        conn.execute(
            "delete from materials where id=%s and workspace_id=%s",
            (material_id, row["target_workspace_id"]),
        )
        changed = True
    if probe_object_reference_roots(conn, [key]):
        return "pending", changed
    return "released", True


def release_package_storage_key_tx(conn: Any, storage_key: str) -> None:
    """Release every eligible owner of one key under one serialization boundary."""
    conn.execute(
        "select pg_advisory_xact_lock(hashtextextended(%s, 0))",
        (f"package-lifecycle-release:{storage_key}",),
    )
    rows = [
        dict(row)
        for row in conn.execute(
            """
            select r.*, o.kind, o.source_workspace_id, o.source_package_id,
              o.target_workspace_id, o.target_id, o.expected_generation
            from package_lifecycle_object_releases r
            join package_lifecycle_operations o on o.id=r.operation_id
            where r.storage_key=%s and r.status<>'released'
            order by r.updated_at, r.operation_id
            limit %s for update of r
            """,
            (storage_key, _MAX_OWNERS_PER_KEY),
        ).fetchall()
    ]
    for _ in range(2):
        progressed = False
        for row in rows:
            if row["status"] == "released":
                continue
            if row["kind"] == "source_tombstone":
                status, changed = _release_source_tx(conn, row, storage_key)
            else:
                status, changed = _release_target_tx(conn, row, storage_key)
            if status == "released":
                _release_row_tx(conn, row, status="released")
                row["status"] = "released"
                changed = True
            else:
                _release_row_tx(
                    conn,
                    row,
                    status="pending",
                    error_code="referenced",
                    error_message="Object is still referenced",
                )
            progressed = progressed or changed
        if all(row["status"] == "released" for row in rows) or not progressed:
            break
    operation_ids = [
        str(row["operation_id"])
        for row in conn.execute(
            "select operation_id from package_lifecycle_object_releases where storage_key=%s",
            (storage_key,),
        ).fetchall()
    ]
    refresh_package_lifecycle_receipts_tx(conn, operation_ids)
