from __future__ import annotations

import json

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
