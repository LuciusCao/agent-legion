"""JobQueries adjunct for immutable-package shares (#1548)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from server.app.jobs.queries.material_intent import (
    publish_material_intents_tx,
    release_material_intents_tx,
    stage_material_intents_tx,
)
from server.app.jobs.queries.package_share_lifecycle import (
    lock_share_target_tx,
    require_share_target_active,
)
from server.app.jobs.queries.package_share_reuse import lock_reused_materials_tx
from server.app.jobs.queries.package_share_run_pins import (
    insert_share_provenances_tx,
    lock_share_inputs_tx,
)
from server.app.services.job_errors import ConflictError, NotFoundError
from server.app.services.package_shares.fields import SHARE_ITEM_DB_COLUMNS as _ITEM_COLUMNS

if TYPE_CHECKING:
    from server.app.services.package_shares.plan import SharePlan


def _one(row: Any) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _require_shareable_package(
    package: dict[str, Any] | None, *, allow_tombstoned: bool = False
) -> None:
    if package is None or package.get("kind") != "immutable":
        raise NotFoundError("Immutable package not found")
    if not allow_tombstoned and package.get("tombstoned_at") is not None:
        raise ConflictError("A tombstoned package cannot create new Shares")
    if package.get("status") not in {"ready", "ready_with_failures"} or not package.get(
        "package_manifest_hash"
    ):
        raise ConflictError("Only a ready immutable package can be shared")


def lock_shareable_package_tx(
    conn: Any, workspace_id: str, package_id: int, package_manifest_hash: str
) -> dict[str, Any]:
    """Hold the source package until the copying root commits, or reject its removal."""
    row = conn.execute(
        "select status, kind, package_manifest_hash, tombstoned_at from workspace_packages"
        " where workspace_id=%s and id=%s and package_manifest_hash=%s for share",
        (workspace_id, package_id, package_manifest_hash),
    ).fetchone()
    package = _one(row)
    _require_shareable_package(package)
    assert package is not None
    return package


class PackageShareQueries:
    """All package-share SQL, with connections supplied by JobQueries only."""

    def __init__(self, job_db: Any) -> None:
        self._job_db = job_db

    def load_source_package(
        self, workspace_id: str, package_id: int
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        with self._job_db.read() as conn:
            package = conn.execute(
                "select * from workspace_packages where workspace_id=%s and id=%s",
                (workspace_id, package_id),
            ).fetchone()
            _require_shareable_package(_one(package))
            items = conn.execute(
                """
                select i.* from release_package_items i
                join release_package_jobs j on j.id=i.package_job_id
                where i.package_id=%s and i.status='ready' and j.status='succeeded'
                order by i.seq
                """,
                (package_id,),
            ).fetchall()
        return dict(package), [dict(row) for row in items]

    def get_by_key(self, source_workspace_id: str, idempotency_key: str) -> dict[str, Any] | None:
        with self._job_db.read() as conn:
            row = conn.execute(
                "select * from package_shares where source_workspace_id=%s and idempotency_key=%s",
                (source_workspace_id, idempotency_key),
            ).fetchone()
        return _one(row)

    def get(
        self, source_workspace_id: str, source_package_id: int, share_id: str
    ) -> dict[str, Any] | None:
        with self._job_db.read() as conn:
            row = conn.execute(
                "select * from package_shares where id=%s and source_workspace_id=%s"
                " and source_package_id=%s",
                (share_id, source_workspace_id, source_package_id),
            ).fetchone()
        return _one(row)

    def find_ready_materials(
        self, workspace_id: str, content_hashes: list[str]
    ) -> dict[str, dict[str, Any]]:
        if not content_hashes:
            return {}
        with self._job_db.read() as conn:
            rows = conn.execute(
                "select id, content_hash, storage_key from materials"
                " where workspace_id=%s and content_hash=ANY(%s) and status='ready'",
                (workspace_id, content_hashes),
            ).fetchall()
        return {str(row["content_hash"]): dict(row) for row in rows}

    def provenance(self, workspace_id: str, material_id: str) -> list[dict[str, Any]]:
        with self._job_db.read() as conn:
            rows = conn.execute(
                "select * from material_provenances where workspace_id=%s and material_id=%s"
                " order by created_at, id",
                (workspace_id, material_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def claim(
        self,
        plan: SharePlan,
        *,
        expected_generation: int,
        claim_token: str,
        stale_after_seconds: int = 900,
    ) -> tuple[dict[str, Any], bool, list[str]]:
        """Insert/restart one attempt and stage its material rows atomically."""
        share = plan.share
        previous_keys: list[str] = []
        with self._job_db.write() as conn:
            lock_share_inputs_tx(conn, plan)
            target = lock_share_target_tx(conn, share, activate=False)
            conn.execute(
                "select pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"package-share:{share['source_workspace_id']}:{share['idempotency_key']}",),
            )
            existing = conn.execute(
                "select * from package_shares where source_workspace_id=%s and idempotency_key=%s"
                " for update",
                (share["source_workspace_id"], share["idempotency_key"]),
            ).fetchone()
            if existing is not None:
                if str(existing["request_hash"]) != str(share["request_hash"]):
                    raise ConflictError("idempotency_key was already used for a different share")
                active = conn.execute(
                    "select status='copying' and claim_token<>'' and claimed_at is not null"
                    " and claimed_at >= current_timestamp - (%s * interval '1 second') as active"
                    " from package_shares where id=%s",
                    (stale_after_seconds, existing["id"]),
                ).fetchone()
                if existing["status"] == "ready" or (active and active["active"]):
                    return dict(existing), False, []
                if int(existing["generation"]) != expected_generation:
                    return dict(existing), False, []
                if int(share["generation"]) != int(existing["generation"]) + 1:
                    return dict(existing), False, []
                if str(share["id"]) != str(existing["id"]):
                    raise ConflictError("package share retry identity changed; retry the request")
            elif expected_generation != 0 or int(share["generation"]) != 1:
                raise ConflictError("package share attempt changed concurrently; retry")

            if existing is None:
                if str(target["status"]) in {"revoked", "deleted"}:
                    target = lock_share_target_tx(conn, share, activate=True)
                share["target_id"] = str(target["id"])
                share["target_generation"] = int(target["generation"])
            else:
                share["target_id"] = str(existing["target_id"])
                share["target_generation"] = int(existing["target_generation"])
            require_share_target_active(target, share)
            lock_shareable_package_tx(
                conn,
                str(share["source_workspace_id"]),
                int(share["source_package_id"]),
                str(share["package_manifest_hash"]),
            )
            lock_reused_materials_tx(conn, str(share["target_workspace_id"]), plan.reuse)

            if existing is None:
                conn.execute(
                    """
                    insert into package_shares(
                      id, source_workspace_id, source_package_id, target_workspace_id,
                      idempotency_key, request_hash, package_manifest_hash, status,
                      generation, claim_token, claimed_at, created_by, target_id, target_generation
                    ) values (%s, %s, %s, %s, %s, %s, %s, 'copying', %s, %s,
                      current_timestamp, %s, %s, %s)
                    """,
                    (
                        share["id"],
                        share["source_workspace_id"],
                        share["source_package_id"],
                        share["target_workspace_id"],
                        share["idempotency_key"],
                        share["request_hash"],
                        share["package_manifest_hash"],
                        share["generation"],
                        claim_token,
                        share["created_by"],
                        share["target_id"],
                        share["target_generation"],
                    ),
                )
            else:
                previous_keys = [
                    str(row["target_storage_key"])
                    for row in conn.execute(
                        "select distinct target_storage_key from package_share_items"
                        " where share_id=%s and generation<%s and target_storage_key<>''",
                        (share["id"], share["generation"]),
                    ).fetchall()
                ]
                if previous_keys:
                    release_material_intents_tx(
                        conn, str(share["target_workspace_id"]), previous_keys
                    )
                conn.execute(
                    """
                    update package_shares set status='copying', generation=%s,
                      claim_token=%s, claimed_at=current_timestamp, receipt_json='{}',
                      error_code='', error_message='', updated_at=current_timestamp, finished_at=null
                    where id=%s
                    """,
                    (share["generation"], claim_token, share["id"]),
                )
                conn.execute(
                    "update package_share_items set status='superseded',"
                    " updated_at=current_timestamp where share_id=%s and status='pending'",
                    (share["id"],),
                )
            self._insert_items_tx(conn, plan.items)
            stage_material_intents_tx(
                conn,
                str(share["target_workspace_id"]),
                plan.intents,
                created_by=str(share["created_by"]),
            )
            row = conn.execute(
                "select * from package_shares where id=%s", (share["id"],)
            ).fetchone()
        if row is None:  # pragma: no cover - inserting/updating transaction owns the row
            raise RuntimeError("package share claim did not return its row")
        return dict(row), True, previous_keys

    @staticmethod
    def _insert_items_tx(conn: Any, items: list[dict[str, Any]]) -> None:
        conn.executemany(
            f"insert into package_share_items({', '.join(_ITEM_COLUMNS)})"
            f" values ({', '.join('%s' for _ in _ITEM_COLUMNS)})",
            [tuple(item.get(column, "") for column in _ITEM_COLUMNS) for item in items],
        )

    def publish(
        self,
        plan: SharePlan,
        *,
        claim_token: str,
        ttl_days: int = 0,
    ) -> dict[str, Any] | None:
        """Atomically publish materials, bundles, provenance and the receipt."""
        share = plan.share
        with self._job_db.write() as conn:
            target = lock_share_target_tx(conn, share, activate=False)
            current = conn.execute(
                "select * from package_shares where id=%s for update", (share["id"],)
            ).fetchone()
            if current is None:
                return None
            if current["status"] == "ready":
                return dict(current)
            require_share_target_active(target, current)
            if (
                current["status"] != "copying"
                or int(current["generation"]) != int(share["generation"])
                or str(current["claim_token"]) != claim_token
            ):
                return None
            package = conn.execute(
                "select status, kind, package_manifest_hash, operation_id, tombstoned_at"
                " from workspace_packages"
                " where workspace_id=%s and id=%s and package_manifest_hash=%s for update",
                (
                    share["source_workspace_id"],
                    share["source_package_id"],
                    share["package_manifest_hash"],
                ),
            ).fetchone()
            _require_shareable_package(_one(package), allow_tombstoned=True)
            operation_id = str(package["operation_id"] or "")
            if operation_id:
                operation = conn.execute(
                    "select status from job_batch_operations where id=%s", (operation_id,)
                ).fetchone()
                if operation is not None and operation["status"] in {"failed", "cancelled"}:
                    raise ConflictError("Package operation is not available for sharing")
            material_ids = publish_material_intents_tx(
                conn,
                str(share["target_workspace_id"]),
                plan.intents,
                reuse=plan.reuse,
                created_by=str(share["created_by"]),
                ttl_days=ttl_days,
            )
            expected_hashes = {str(item["target_content_hash"]) for item in plan.items}
            if any(material_ids.get(digest) is None for digest in expected_hashes):
                raise ConflictError("Package-share material publication was incomplete")
            rows = conn.execute(
                "select id, storage_key from materials where workspace_id=%s and id=ANY(%s)",
                (
                    share["target_workspace_id"],
                    sorted({str(material_ids[digest]) for digest in expected_hashes}),
                ),
            ).fetchall()
            storage_keys = {str(row["id"]): str(row["storage_key"]) for row in rows}
            self._insert_bundles_tx(conn, plan, material_ids)
            self._update_items_tx(
                conn,
                plan,
                material_ids,
                storage_keys,
                {str(intent["material_id"]) for intent in plan.intents},
            )
            insert_share_provenances_tx(conn, plan, material_ids)
            receipt = dict(plan.receipt)
            manifest = next(item for item in plan.items if item["item_kind"] == "manifest")
            receipt["manifest_material_id"] = material_ids[str(manifest["target_content_hash"])]
            updated = conn.execute(
                """
                update package_shares set status='ready', receipt_json=%s,
                  claim_token='', claimed_at=null, error_code='', error_message='',
                  updated_at=current_timestamp, finished_at=current_timestamp
                where id=%s and generation=%s and claim_token=%s and status='copying'
                returning *
                """,
                (
                    json.dumps(receipt, ensure_ascii=False, sort_keys=True),
                    share["id"],
                    share["generation"],
                    claim_token,
                ),
            ).fetchone()
        return _one(updated)

    @staticmethod
    def _insert_bundles_tx(conn: Any, plan: SharePlan, material_ids: dict[str, str | None]) -> None:
        bundle_rows, member_rows = [], []
        for bundle in plan.bundles:
            unique_sizes = {
                str(material_ids[item["target_content_hash"]]): int(item["target_size_bytes"])
                for item in bundle["members"]
            }
            bundle_rows.append(
                (
                    bundle["id"],
                    plan.share["target_workspace_id"],
                    bundle["name"],
                    sum(unique_sizes.values()),
                    len(bundle["members"]),
                    plan.share["created_by"],
                )
            )
            for ordinal, item in enumerate(
                sorted(bundle["members"], key=lambda member: str(member["member_path"]))
            ):
                member_rows.append(
                    (
                        bundle["id"],
                        material_ids[item["target_content_hash"]],
                        item["member_path"],
                        ordinal,
                    )
                )
        conn.executemany(
            "insert into material_bundles(id, workspace_id, name, total_size_bytes,"
            " file_count, created_by) values (%s, %s, %s, %s, %s, %s)",
            bundle_rows,
        )
        conn.executemany(
            "insert into material_bundle_members(bundle_id, material_id, path, ordinal)"
            " values (%s, %s, %s, %s)",
            member_rows,
        )

    @staticmethod
    def _update_items_tx(
        conn: Any,
        plan: SharePlan,
        material_ids: dict[str, str | None],
        storage_keys: dict[str, str],
        own_ids: set[str],
    ) -> None:
        values = []
        for item in plan.items:
            material_id = str(material_ids[item["target_content_hash"]])
            values.append(
                (
                    material_id,
                    storage_keys[material_id],
                    "ready" if material_id in own_ids else "reused",
                    item["id"],
                    plan.share["id"],
                    plan.share["generation"],
                )
            )
        conn.executemany(
            "update package_share_items set target_material_id=%s, target_storage_key=%s,"
            " status=%s, updated_at=current_timestamp"
            " where id=%s and share_id=%s and generation=%s",
            values,
        )

    def mark_failed(
        self,
        share_id: str,
        generation: int,
        claim_token: str,
        code: str,
        detail: str,
    ) -> None:
        with self._job_db.write() as conn:
            conn.execute(
                """
                update package_shares set status='failed', error_code=%s, error_message=%s,
                  claim_token='', claimed_at=null, updated_at=current_timestamp,
                  finished_at=current_timestamp
                where id=%s and generation=%s and claim_token=%s and status='copying'
                """,
                (code, detail[:2000], share_id, generation, claim_token),
            )
            conn.execute(
                "update package_share_items set status='failed', reason_code=%s, message=%s,"
                " updated_at=current_timestamp where share_id=%s and generation=%s"
                " and status='pending'",
                (code, detail[:2000], share_id, generation),
            )
