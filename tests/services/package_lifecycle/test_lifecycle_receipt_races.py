from __future__ import annotations

import threading
import uuid
from unittest.mock import patch

import server.app.jobs.queries.package_lifecycle_releases as release_queries
from server.app.jobs.queries.package_lifecycle import create_target_delete_operation
from server.app.jobs.queries.package_lifecycle_releases import release_package_storage_key_tx
from tests.fakes.storage import FakeObjectStorage
from tests.helpers.pg_waits import backend_pid, wait_until_blocked_by
from tests.services.package_shares.helpers import (
    SOURCE_WS,
    TARGET_WS,
    materials,
    seed_lightweight_package,
    share,
    share_service,
)


def _release_key(job_db, operation_id: str, owner_id: str) -> str:
    with job_db.read() as conn:
        row = conn.execute(
            "select storage_key from package_lifecycle_object_releases"
            " where operation_id=%s and owner_id=%s",
            (operation_id, owner_id),
        ).fetchone()
    assert row is not None
    return str(row["storage_key"])


def test_two_target_receipts_lock_in_order_across_concurrent_keys(job_db, monkeypatch) -> None:
    storage = FakeObjectStorage()
    package_id = seed_lightweight_package(job_db, storage, 1, id_prefix="receipt-race")
    service = share_service(job_db, storage)
    first = share(service, package_id, key="receipt-race-share-1")
    with patch(
        "server.app.jobs.queries.package_lifecycle.uuid.uuid4",
        return_value=uuid.UUID(int=2),
    ):
        first_operation = create_target_delete_operation(
            job_db,
            SOURCE_WS,
            package_id,
            TARGET_WS,
            expected_generation=1,
            requested_by="target-editor",
            idempotency_key="receipt-race-delete-1",
        )
    second = share(service, package_id, key="receipt-race-share-2")
    with patch(
        "server.app.jobs.queries.package_lifecycle.uuid.uuid4",
        return_value=uuid.UUID(int=1),
    ):
        second_operation = create_target_delete_operation(
            job_db,
            SOURCE_WS,
            package_id,
            TARGET_WS,
            expected_generation=3,
            requested_by="target-editor",
            idempotency_key="receipt-race-delete-3",
        )
    assert first_operation > second_operation
    operation_ids = [first_operation, second_operation]

    bundle_ids = [row["id"] for row in [*first["bundles"], *second["bundles"]]]
    with job_db.write() as conn:
        conn.execute(
            "update package_share_items set target_bundle_id='' where share_id=any(%s)",
            ([first["id"], second["id"]],),
        )
        conn.execute("delete from material_bundle_members where bundle_id=any(%s)", (bundle_ids,))
        conn.execute("delete from material_bundles where id=any(%s)", (bundle_ids,))
        material_id = str(
            conn.execute(
                "select target_material_id from package_share_items"
                " where share_id=%s and item_kind='artifact'",
                (first["id"],),
            ).fetchone()["target_material_id"]
        )

    second_manifest_key = _release_key(
        job_db, second_operation, str(second["manifest_material_id"])
    )
    with job_db.write() as conn:
        release_package_storage_key_tx(conn, second_manifest_key)
    shared_key = _release_key(job_db, first_operation, material_id)
    first_manifest_key = _release_key(job_db, first_operation, str(first["manifest_material_id"]))

    original_refresh = release_queries.refresh_package_lifecycle_receipts_tx
    first_refreshed = threading.Event()
    commit_first = threading.Event()
    holder_pids = []
    errors = []

    def coordinated_refresh(conn, ids):
        original_refresh(conn, ids)
        if threading.current_thread().name == "receipt-shared":
            holder_pids.append(backend_pid(conn))
            first_refreshed.set()
            assert commit_first.wait(timeout=15)

    def release_named_key(key: str, name: str) -> None:
        threading.current_thread().name = name
        try:
            with job_db.write() as conn:
                release_package_storage_key_tx(conn, key)
        except Exception as exc:
            errors.append((name, exc))

    monkeypatch.setattr(
        release_queries, "refresh_package_lifecycle_receipts_tx", coordinated_refresh
    )
    shared = threading.Thread(target=release_named_key, args=(shared_key, "receipt-shared"))
    shared.start()
    assert first_refreshed.wait(timeout=15)
    manifest = threading.Thread(
        target=release_named_key, args=(first_manifest_key, "receipt-manifest")
    )
    manifest.start()
    try:
        wait_until_blocked_by(holder_pids[0], thread=manifest)
    finally:
        commit_first.set()
    shared.join(timeout=15)
    manifest.join(timeout=15)
    assert not shared.is_alive() and not manifest.is_alive()
    assert not errors

    with job_db.read() as conn:
        release_rows = conn.execute(
            "select status from package_lifecycle_object_releases where operation_id=any(%s)",
            (operation_ids,),
        ).fetchall()
        receipts = conn.execute(
            "select id, status, released_count, pending_count, failed_count"
            " from package_lifecycle_operations where id=any(%s) order by expected_generation",
            (operation_ids,),
        ).fetchall()
    assert len(release_rows) == 5
    assert all(row["status"] == "released" for row in release_rows)
    assert [
        (row["status"], row["released_count"], row["pending_count"], row["failed_count"])
        for row in receipts
    ] == [("completed", 2, 0, 0), ("completed", 3, 0, 0)]

    retries = [
        job_db.release_package_lifecycle_operation(operation_id) for operation_id in operation_ids
    ]
    assert [row["status"] for row in retries] == ["completed", "completed"]
    readable = [
        job_db.get_package_lifecycle_operation(SOURCE_WS, package_id, operation_id)
        for operation_id in operation_ids
    ]
    assert [(row["status"], row["released_count"], row["pending_count"]) for row in readable] == [
        ("completed", 2, 0),
        ("completed", 3, 0),
    ]
    assert materials(job_db) == []
