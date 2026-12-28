from __future__ import annotations

import json
import uuid
from unittest.mock import patch

from server.app.jobs.queries.package_lifecycle import create_target_delete_operation
from server.app.jobs.queries.package_share_lifecycle import PackageShareLifecycleQueries
from tests.fakes.storage import FakeObjectStorage
from tests.services.artifact_release.release_package_helpers import create_job
from tests.services.package_shares.helpers import (
    SOURCE_WS,
    TARGET_WS,
    materials,
    ready_package,
    seed_lightweight_package,
    share,
    share_row,
    share_service,
)


def _revoke(job_db, package_id: int) -> None:
    admin = job_db.get_user_credentials("p2-lifecycle-admin") or job_db.create_user(
        "p2-lifecycle-admin", role="admin"
    )
    queries = PackageShareLifecycleQueries(job_db)
    operation, _ = queries.create_revoke_operation(
        SOURCE_WS,
        package_id,
        TARGET_WS,
        expected_generation=1,
        requested_by=str(admin["id"]),
        idempotency_key=f"p2-revoke-{package_id}",
        ttl_seconds=3600,
    )
    outcome, _ = queries.confirm_revoke(
        SOURCE_WS,
        package_id,
        str(operation["id"]),
        expected_payload_hash=str(operation["payload_hash"]),
        expected_version=int(operation["version"]),
        confirmation_key=f"p2-confirm-{package_id}",
        confirmer=admin,
    )
    assert outcome == "confirmed"


def test_revoke_then_delete_cleans_historical_share_generation(job_db, settings) -> None:
    storage = FakeObjectStorage()
    package, _jobs, _ = ready_package(job_db, settings, storage, [b"revoke-delete"])
    share(share_service(job_db, storage), package["package_id"])
    _revoke(job_db, int(package["package_id"]))
    with job_db.read() as conn:
        target = conn.execute(
            "select generation, status from package_share_targets where source_package_id=%s",
            (package["package_id"],),
        ).fetchone()
        assert (target["generation"], target["status"]) == (2, "revoked")

    operation_id = create_target_delete_operation(
        job_db,
        SOURCE_WS,
        package["package_id"],
        TARGET_WS,
        expected_generation=2,
        requested_by="target-editor",
        idempotency_key="delete-after-revoke",
    )
    operation = job_db.release_package_lifecycle_operation(operation_id)

    assert operation["status"] == "completed"
    assert operation["released_count"] == 2
    assert operation["pending_count"] == operation["failed_count"] == 0
    assert materials(job_db) == []
    retry_id = create_target_delete_operation(
        job_db,
        SOURCE_WS,
        package["package_id"],
        TARGET_WS,
        expected_generation=2,
        requested_by="target-editor",
        idempotency_key="delete-after-revoke",
    )
    assert retry_id == operation_id
    retry = job_db.release_package_lifecycle_operation(retry_id)
    assert retry["released_count"] == 2
    assert retry["status"] == "completed"


def test_release_batch_rotates_past_blocked_prefix(job_db, settings) -> None:
    storage = FakeObjectStorage()
    package_id = seed_lightweight_package(
        job_db, storage, 101, distinct_hashes=True, id_prefix="fair-batch"
    )
    share(share_service(job_db, storage), package_id)
    rows = sorted(materials(job_db), key=lambda row: row["storage_key"])
    assert len(rows) == 102
    with job_db.write() as conn:
        conn.execute(
            "insert into runs(id, workspace_id, source_kind, frozen_pins_json)"
            " values ('blocked-prefix-run', %s, 'test', %s)",
            (
                TARGET_WS,
                json.dumps(
                    {
                        "package_shares": {
                            "inputs": [
                                {"type": "material", "id": row["id"], "pins": []}
                                for row in rows[:100]
                            ]
                        }
                    }
                ),
            ),
        )
    operation_id = create_target_delete_operation(
        job_db,
        SOURCE_WS,
        package_id,
        TARGET_WS,
        expected_generation=1,
        requested_by="target-editor",
        idempotency_key="fair-batch-delete",
    )

    first = job_db.release_package_lifecycle_operation(operation_id)
    assert first["pending_count"] == 102
    second = job_db.release_package_lifecycle_operation(operation_id)
    assert second["released_count"] == 2
    assert second["pending_count"] == 100
    assert second["status"] == "pending"

    with job_db.write() as conn:
        conn.execute("delete from runs where id='blocked-prefix-run'")
    completed = job_db.release_package_lifecycle_operation(operation_id)
    assert completed["status"] == "completed"
    assert completed["released_count"] == 102
    assert completed["pending_count"] == completed["failed_count"] == 0
    assert materials(job_db) == []


def test_reused_key_waits_for_own_bundle_before_completion(job_db, settings) -> None:
    storage = FakeObjectStorage()
    first_package = seed_lightweight_package(job_db, storage, 1, id_prefix="bundle-owner")
    second_package = seed_lightweight_package(job_db, storage, 1, id_prefix="bundle-reuser")
    service = share_service(job_db, storage)
    share(service, first_package, key="bundle-owner-share")
    receipt = share(service, second_package, key="bundle-reuser-share")
    bundle_id = receipt["bundles"][0]["id"]
    historical = create_job(job_db, TARGET_WS, "reused-bundle-history")
    with job_db.write() as conn:
        conn.execute(
            "update jobs set input_json=%s where id=%s",
            (json.dumps({"type": "bundle", "bundle_id": bundle_id}), historical["id"]),
        )
    operation_id = create_target_delete_operation(
        job_db,
        SOURCE_WS,
        second_package,
        TARGET_WS,
        expected_generation=1,
        requested_by="target-editor",
        idempotency_key="delete-reused-bundle",
    )

    pending = job_db.release_package_lifecycle_operation(operation_id)
    assert pending["status"] == "pending"
    assert pending["released_count"] == 1
    assert pending["pending_count"] == 1
    with job_db.read() as conn:
        assert (
            conn.execute("select 1 from material_bundles where id=%s", (bundle_id,)).fetchone()
            is not None
        )
        assert (
            conn.execute(
                "select 1 from materials where id=%s", (receipt["manifest_material_id"],)
            ).fetchone()
            is None
        )

    with job_db.write() as conn:
        conn.execute("delete from jobs where id=%s", (historical["id"],))
    completed = job_db.release_package_lifecycle_operation(operation_id)
    assert completed["status"] == "completed"
    assert completed["released_count"] == 2
    with job_db.read() as conn:
        assert (
            conn.execute("select 1 from material_bundles where id=%s", (bundle_id,)).fetchone()
            is None
        )
        reused = conn.execute(
            "select target_material_id from package_share_items where share_id=%s"
            " and item_kind='artifact'",
            (receipt["id"],),
        ).fetchone()
        assert (
            conn.execute(
                "select 1 from materials where id=%s", (reused["target_material_id"],)
            ).fetchone()
            is not None
        )


def test_owner_batch_rotates_to_latest_operation_without_losing_rows(job_db) -> None:
    storage = FakeObjectStorage()
    package_id = seed_lightweight_package(job_db, storage, 1, id_prefix="owner-fairness")
    service = share_service(job_db, storage)
    first = share(service, package_id, key="owner-fair-share-1")
    with job_db.read() as conn:
        material_id = str(
            conn.execute(
                "select target_material_id from package_share_items"
                " where share_id=%s and item_kind='artifact'",
                (first["id"],),
            ).fetchone()["target_material_id"]
        )
    historical = create_job(job_db, TARGET_WS, "owner-fairness-history")
    with job_db.write() as conn:
        conn.execute(
            "update jobs set input_json=%s where id=%s",
            (json.dumps({"type": "material", "material_id": material_id}), historical["id"]),
        )

    operation_ids = []
    for sequence in range(1, 33):
        expected_generation = sequence * 2 - 1
        with patch(
            "server.app.jobs.queries.package_lifecycle.uuid.uuid4",
            return_value=uuid.UUID(int=sequence),
        ):
            operation_ids.append(
                create_target_delete_operation(
                    job_db,
                    SOURCE_WS,
                    package_id,
                    TARGET_WS,
                    expected_generation=expected_generation,
                    requested_by="target-editor",
                    idempotency_key=f"owner-fair-delete-{sequence}",
                )
            )
        current = share(service, package_id, key=f"owner-fair-share-{sequence + 1}")
        assert share_row(job_db, current["id"])["target_generation"] == expected_generation + 2

    oldest = job_db.release_package_lifecycle_operation(operation_ids[0])
    assert (oldest["status"], oldest["released_count"], oldest["pending_count"]) == (
        "pending",
        1,
        1,
    )
    with job_db.read() as conn:
        artifact_release = conn.execute(
            "select attempt_count from package_lifecycle_object_releases"
            " where operation_id=%s and owner_id=%s",
            (operation_ids[0], material_id),
        ).fetchone()
        latest_item = conn.execute(
            "select target_released_at from package_share_items"
            " where share_id=%s and item_kind='artifact'",
            (current["id"],),
        ).fetchone()
        assert artifact_release["attempt_count"] >= 1
        assert latest_item["target_released_at"] is None
        assert conn.execute("select 1 from materials where id=%s", (material_id,)).fetchone()

    with job_db.write() as conn:
        conn.execute("delete from jobs where id=%s", (historical["id"],))
    with patch(
        "server.app.jobs.queries.package_lifecycle.uuid.uuid4",
        return_value=uuid.UUID(int=33),
    ):
        latest_id = create_target_delete_operation(
            job_db,
            SOURCE_WS,
            package_id,
            TARGET_WS,
            expected_generation=65,
            requested_by="target-editor",
            idempotency_key="owner-fair-delete-33",
        )
    operation_ids.append(latest_id)
    assert operation_ids == sorted(operation_ids)

    for _ in range(3):
        latest = job_db.release_package_lifecycle_operation(latest_id)
        if latest["status"] == "completed":
            break
    assert (latest["status"], latest["released_count"], latest["pending_count"]) == (
        "completed",
        34,
        0,
    )
    with job_db.read() as conn:
        assert (
            conn.execute("select 1 from materials where id=%s", (material_id,)).fetchone() is None
        )

    for _ in range(80):
        with job_db.read() as conn:
            pending = conn.execute(
                "select id from package_lifecycle_operations"
                " where id=any(%s) and status='pending'"
                " order by expected_generation limit 1",
                (operation_ids,),
            ).fetchone()
        if pending is None:
            break
        job_db.release_package_lifecycle_operation(str(pending["id"]))
    else:
        raise AssertionError("owner operations did not drain within the bounded retry budget")

    with job_db.read() as conn:
        receipts = conn.execute(
            "select id, status, expected_generation, released_count, pending_count, failed_count"
            " from package_lifecycle_operations where id=any(%s)",
            (operation_ids,),
        ).fetchall()
        release_rows = conn.execute(
            "select operation_id, storage_key, status from package_lifecycle_object_releases"
            " where operation_id=any(%s)",
            (operation_ids,),
        ).fetchall()
    assert len(receipts) == 33
    assert all(
        row["status"] == "completed"
        and row["released_count"] == (row["expected_generation"] + 3) // 2
        and row["pending_count"] == row["failed_count"] == 0
        for row in receipts
    )
    expected_row_count = sum(sequence + 1 for sequence in range(1, 34))
    assert len(release_rows) == expected_row_count
    assert (
        len({(row["operation_id"], row["storage_key"]) for row in release_rows})
        == expected_row_count
    )
    assert all(row["status"] == "released" for row in release_rows)
    assert materials(job_db) == []
