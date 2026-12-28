from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from server.app.db.connection import connect_database
from server.app.jobs.queries.package_lifecycle import create_target_delete_operation
from server.app.jobs.queries.package_share_run_pins import resolve_current_package_share_pins_tx
from server.app.services.job_errors import ConflictError
from tests.fakes.storage import FakeObjectStorage
from tests.helpers.pg_waits import backend_pid, wait_until_blocked_by
from tests.services.package_shares.helpers import (
    SOURCE_WS,
    TARGET_WS,
    materials,
    ready_package,
    share,
    share_service,
)


def test_accepted_share_finishes_after_source_tombstone_and_releases_source_later(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    package, _jobs, package_service = ready_package(job_db, settings, storage, [b"accepted-copy"])
    service = share_service(job_db, storage)
    import server.app.services.package_shares.service as share_module

    original_copy = share_module.copy_material_objects
    copy_started = threading.Event()
    finish_copy = threading.Event()

    def blocked_copy(*args):
        copy_started.set()
        assert finish_copy.wait(timeout=15)
        return original_copy(*args)

    monkeypatch.setattr(share_module, "copy_material_objects", blocked_copy)
    with ThreadPoolExecutor(max_workers=2) as pool:
        sharing = pool.submit(
            service.share,
            SOURCE_WS,
            package["package_id"],
            target_workspace_id=TARGET_WS,
            idempotency_key="accepted-before-tombstone",
            created_by="user:editor",
        )
        assert copy_started.wait(timeout=15)
        deleting = pool.submit(
            package_service.delete_workspace_package, SOURCE_WS, package["package_id"]
        )
        operation = deleting.result(timeout=15)
        assert operation["status"] == "pending"
        assert operation["pending_count"] == 1
        finish_copy.set()
        receipt = sharing.result(timeout=15)

    assert receipt["status"] == "ready"
    completed = package_service.delete_workspace_package(SOURCE_WS, package["package_id"])
    assert completed["id"] == operation["id"]
    assert completed["status"] == "completed"
    with pytest.raises(ConflictError, match="tombstoned"):
        service.share(
            SOURCE_WS,
            package["package_id"],
            target_workspace_id=TARGET_WS,
            idempotency_key="new-after-tombstone",
            created_by="user:editor",
        )


def test_accept_job_commit_wins_target_delete_and_history_stays_readable(job_db, settings) -> None:
    storage = FakeObjectStorage()
    package, _jobs, _ = ready_package(job_db, settings, storage, [b"accept-race"])
    receipt = share(share_service(job_db, storage), package["package_id"])
    holder = connect_database(job_db.dsn_identity)
    outcome = []
    try:
        with holder:
            pins = resolve_current_package_share_pins_tx(
                holder,
                TARGET_WS,
                [{"type": "material", "id": receipt["manifest_material_id"]}],
            )
            assert pins["inputs"][0]["pins"]
            holder.execute(
                "insert into jobs(id, workspace_id, source_type, source_id, input_json)"
                " values ('accepted-target-job', %s, 'test', 'accepted', %s)",
                (
                    TARGET_WS,
                    json.dumps(
                        {"type": "material", "material_id": receipt["manifest_material_id"]}
                    ),
                ),
            )
            holder_pid = backend_pid(holder)

            def delete_target() -> None:
                operation_id = create_target_delete_operation(
                    job_db,
                    SOURCE_WS,
                    package["package_id"],
                    TARGET_WS,
                    expected_generation=1,
                    requested_by="target-editor",
                    idempotency_key="delete-after-accept",
                )
                outcome.append(job_db.release_package_lifecycle_operation(operation_id))

            thread = threading.Thread(target=delete_target)
            thread.start()
            wait_until_blocked_by(holder_pid, thread=thread)
        thread.join(timeout=15)
    finally:
        holder.close()

    assert not thread.is_alive()
    assert len(outcome) == 1
    assert outcome[0]["status"] == "pending"
    assert outcome[0]["pending_count"] == 1
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select 1 from materials where id=%s", (receipt["manifest_material_id"],)
            ).fetchone()
            is not None
        )
        with pytest.raises(ValueError, match="revoked or unavailable"):
            resolve_current_package_share_pins_tx(
                conn,
                TARGET_WS,
                [{"type": "material", "id": receipt["manifest_material_id"]}],
            )


def test_old_delete_cannot_remove_explicit_new_target_generation(job_db, settings) -> None:
    storage = FakeObjectStorage()
    package, _jobs, _ = ready_package(job_db, settings, storage, [b"new-generation"])
    service = share_service(job_db, storage)
    share(service, package["package_id"], key="old-generation-share")
    old_operation_id = create_target_delete_operation(
        job_db,
        SOURCE_WS,
        package["package_id"],
        TARGET_WS,
        expected_generation=1,
        requested_by="target-editor",
        idempotency_key="delete-old-generation",
    )

    new_receipt = share(service, package["package_id"], key="explicit-new-generation-share")
    assert new_receipt["status"] == "ready"
    old_receipt = job_db.release_package_lifecycle_operation(old_operation_id)
    assert old_receipt["status"] == "pending"
    assert len(materials(job_db)) == 2

    new_operation_id = create_target_delete_operation(
        job_db,
        SOURCE_WS,
        package["package_id"],
        TARGET_WS,
        expected_generation=3,
        requested_by="target-editor",
        idempotency_key="delete-new-generation",
    )
    new_receipt = job_db.release_package_lifecycle_operation(new_operation_id)
    old_receipt = job_db.get_package_lifecycle_operation(
        SOURCE_WS, package["package_id"], old_operation_id
    )
    assert new_receipt["status"] == old_receipt["status"] == "completed"
    assert materials(job_db) == []


def test_failed_new_share_cannot_resurrect_deleted_target_or_tombstoned_source(
    job_db, settings
) -> None:
    storage = FakeObjectStorage()
    package, _jobs, package_service = ready_package(job_db, settings, storage, [b"no-revive"])
    service = share_service(job_db, storage)
    share(service, package["package_id"])
    operation_id = create_target_delete_operation(
        job_db,
        SOURCE_WS,
        package["package_id"],
        TARGET_WS,
        expected_generation=1,
        requested_by="target-editor",
        idempotency_key="delete-before-source-tombstone",
    )
    package_service.delete_workspace_package(SOURCE_WS, package["package_id"])

    with pytest.raises(ConflictError, match="tombstoned"):
        share(service, package["package_id"], key="forbidden-resurrection")

    with job_db.read() as conn:
        target = conn.execute(
            "select status, generation from package_share_targets where source_package_id=%s",
            (package["package_id"],),
        ).fetchone()
        source = conn.execute(
            "select tombstoned_at from workspace_packages where id=%s",
            (package["package_id"],),
        ).fetchone()
        assert (target["status"], target["generation"]) == ("deleted", 2)
        assert source["tombstoned_at"] is not None
    completed = job_db.release_package_lifecycle_operation(operation_id)
    assert completed["status"] == "completed"


def test_stale_build_compensation_cannot_resurrect_source_tombstone(job_db, settings) -> None:
    storage = FakeObjectStorage()
    package, _jobs, package_service = ready_package(job_db, settings, storage, [b"stale-build"])
    package_id = int(package["package_id"])
    with job_db.write() as conn:
        conn.execute(
            "update workspace_packages set status='building', build_token='stale-token' where id=%s",
            (package_id,),
        )
        conn.execute(
            "update release_package_jobs set status='building' where package_id=%s", (package_id,)
        )
        conn.execute(
            "update release_package_items set status='pending' where package_id=%s", (package_id,)
        )
        identities = conn.execute(
            "select j.id as package_job_id, i.id as item_id from release_package_jobs j"
            " join release_package_items i on i.package_job_id=j.id where j.package_id=%s",
            (package_id,),
        ).fetchone()

    operation = package_service.delete_workspace_package(SOURCE_WS, package_id)

    assert operation["status"] == "completed"
    assert job_db.claim_release_package_build(package_id, "new-token") is None
    assert job_db.start_release_package_job(identities["package_job_id"], "stale-token") is None
    assert (
        job_db.mark_release_package_item_ready(
            identities["item_id"], "stale-token", content_hash="0" * 64, size_bytes=1
        )
        is None
    )
    assert (
        job_db.fail_release_package_job(
            identities["package_job_id"], "stale-token", reason_code="stale", message="stale"
        )
        is None
    )
    job_db.fail_release_package(package_id, "stale failure")
    assert (
        job_db.finalize_release_package(
            package_id,
            "stale-token",
            status="ready",
            package_manifest_hash="f" * 64,
            path="",
            size_bytes=1,
            succeeded_count=1,
            failed_count=0,
        )
        is None
    )
    with job_db.read() as conn:
        current = conn.execute(
            "select status, package_manifest_hash, tombstoned_at from workspace_packages where id=%s",
            (package_id,),
        ).fetchone()
        assert current["status"] == "cancelled"
        assert current["package_manifest_hash"] == package["package_manifest_hash"]
        assert current["tombstoned_at"] is not None
    source_keys = {row["storage_key"] for row in job_db.list_release_package_items(package_id)}
    assert all(key in storage.objects for key in source_keys)
