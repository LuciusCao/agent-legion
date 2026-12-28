from __future__ import annotations

import json
from pathlib import Path

import pytest

from server.app.jobs.queries.package_lifecycle import create_target_delete_operation
from server.app.jobs.queries.package_share_run_pins import resolve_current_package_share_pins_tx
from server.app.services.job_errors import ConflictError, NotFoundError
from server.app.services.material_bundle_cache import bundle_runtime_block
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


def _target_delete(job_db, package_id: int, *, key: str = "delete-target", generation: int = 1):
    operation_id = create_target_delete_operation(
        job_db,
        SOURCE_WS,
        package_id,
        TARGET_WS,
        expected_generation=generation,
        requested_by="target-editor",
        idempotency_key=key,
    )
    return operation_id, job_db.release_package_lifecycle_operation(operation_id)


def _target_input(job_db, bundle_id: str, job_id: str) -> None:
    job = create_job(job_db, TARGET_WS, job_id)
    with job_db.write() as conn:
        conn.execute(
            "update jobs set input_json=%s where id=%s",
            (json.dumps({"type": "bundle", "bundle_id": bundle_id}), job["id"]),
        )


def test_source_tombstone_is_persistent_and_blocks_only_new_work(job_db, settings) -> None:
    storage = FakeObjectStorage()
    package, _jobs, package_service = ready_package(job_db, settings, storage, [b"frozen"])
    service = share_service(job_db, storage)
    receipt = share(service, package["package_id"])
    source_keys = {
        row["storage_key"]
        for row in job_db.list_release_package_items(package["package_id"], ready_only=True)
    }

    operation = package_service.delete_workspace_package(SOURCE_WS, package["package_id"])

    assert operation["kind"] == "source_tombstone"
    assert operation["status"] == "completed"
    assert operation["released_count"] == len(source_keys)
    assert operation["pending_count"] == operation["failed_count"] == 0
    assert all("storage_key" not in release for release in operation["releases"])
    assert job_db.get_workspace_package(SOURCE_WS, package["package_id"]) is None
    assert job_db.existing_object_storage_keys(list(source_keys)) == set()
    assert share(service, package["package_id"]) == receipt
    with pytest.raises(ConflictError, match="tombstoned"):
        share(service, package["package_id"], key="new-share-after-tombstone")
    with job_db.read() as conn:
        package_row = conn.execute(
            "select tombstoned_at from workspace_packages where id=%s",
            (package["package_id"],),
        ).fetchone()
        assert package_row["tombstoned_at"] is not None
        with pytest.raises(ValueError, match="revoked or unavailable"):
            resolve_current_package_share_pins_tx(
                conn,
                TARGET_WS,
                [{"type": "material", "id": receipt["manifest_material_id"]}],
            )

    replay = package_service.delete_workspace_package(SOURCE_WS, package["package_id"])
    assert replay["id"] == operation["id"]
    assert replay["released_count"] == operation["released_count"]
    fetched = package_service.get_package_lifecycle_operation(
        SOURCE_WS, package["package_id"], operation["id"]
    )
    assert fetched == replay


def test_target_delete_releases_zero_reference_materials_and_bundles(job_db, settings) -> None:
    storage = FakeObjectStorage()
    package, _jobs, _ = ready_package(job_db, settings, storage, [b"zero-reference"])
    receipt = share(share_service(job_db, storage), package["package_id"])
    target_keys = {row["storage_key"] for row in materials(job_db)}

    operation_id, operation = _target_delete(job_db, package["package_id"])

    assert operation["status"] == "completed"
    assert operation["released_count"] == len(target_keys) == 2
    assert operation["pending_count"] == operation["failed_count"] == 0
    assert materials(job_db) == []
    assert job_db.existing_object_storage_keys(list(target_keys)) == set()
    with job_db.read() as conn:
        target = conn.execute(
            "select status, generation from package_share_targets where source_package_id=%s",
            (package["package_id"],),
        ).fetchone()
        assert (target["status"], target["generation"]) == ("deleted", 2)
        assert conn.execute("select 1 from material_bundles").fetchone() is None
        assert (
            conn.execute(
                "select 1 from package_shares where id=%s and status='ready'", (receipt["id"],)
            ).fetchone()
            is not None
        )

    retry_id, retry = _target_delete(job_db, package["package_id"])
    assert retry_id == operation_id
    assert retry["released_count"] == 2
    assert retry["pending_count"] == retry["failed_count"] == 0
    assert retry["status"] == "completed"


def test_target_delete_preserves_historical_job_input_until_job_release(
    job_db, settings, tmp_path: Path
) -> None:
    storage = FakeObjectStorage()
    package, _jobs, _ = ready_package(job_db, settings, storage, [b"historical"])
    receipt = share(share_service(job_db, storage), package["package_id"])
    bundle_id = receipt["bundles"][0]["id"]
    _target_input(job_db, bundle_id, "historical-target-job")

    operation_id, operation = _target_delete(job_db, package["package_id"])

    assert operation["status"] == "pending"
    assert (operation["released_count"], operation["pending_count"]) == (1, 1)
    block = bundle_runtime_block(
        job_db,
        tmp_path,
        TARGET_WS,
        {"input_json": {"type": "bundle", "bundle_id": bundle_id}},
        storage=storage,
    )
    assert block is not None
    assert (Path(block["path"]) / "result.json").read_bytes() == b"historical"

    with job_db.write() as conn:
        conn.execute("delete from jobs where workspace_id=%s", (TARGET_WS,))
    completed = job_db.release_package_lifecycle_operation(operation_id)
    assert completed["status"] == "completed"
    assert completed["released_count"] == 2
    assert materials(job_db) == []


def test_multiple_shares_release_same_key_only_after_last_target(job_db, settings) -> None:
    storage = FakeObjectStorage()
    first_package = seed_lightweight_package(job_db, storage, 1, id_prefix="first-owner")
    second_package = seed_lightweight_package(job_db, storage, 1, id_prefix="second-reuser")
    service = share_service(job_db, storage)
    share(service, first_package, key="first-owner-share")
    share(service, second_package, key="second-reuser-share")
    target_rows = materials(job_db)
    assert len(target_rows) == 3
    target_keys = {row["storage_key"] for row in target_rows}
    with job_db.read() as conn:
        shared_keys = {
            str(row["target_storage_key"])
            for row in conn.execute(
                "select target_storage_key from package_share_items"
                " where target_storage_key<>'' group by target_storage_key"
                " having count(distinct share_id)>1"
            ).fetchall()
        }
    assert len(shared_keys) == 1

    first_id, first = _target_delete(job_db, first_package, key="delete-first-owner")
    assert first["status"] == "pending"
    assert first["pending_count"] == 1
    assert first["released_count"] == 1
    assert len(materials(job_db)) == 2
    assert shared_keys <= job_db.existing_object_storage_keys(list(shared_keys))

    second_id, second = _target_delete(job_db, second_package, key="delete-second-reuser")
    assert second["status"] == "completed"
    assert second["released_count"] == 2
    first_receipt = job_db.get_package_lifecycle_operation(SOURCE_WS, first_package, first_id)
    second_receipt = job_db.get_package_lifecycle_operation(SOURCE_WS, second_package, second_id)
    assert first_receipt["status"] == second_receipt["status"] == "completed"
    assert first_receipt["released_count"] == second_receipt["released_count"] == 2
    assert materials(job_db) == []
    assert job_db.existing_object_storage_keys(list(target_keys)) == set()


def test_failed_key_has_durable_error_and_recovers_without_resurrecting_target(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    package, _jobs, _ = ready_package(job_db, settings, storage, [b"recover"])
    share(share_service(job_db, storage), package["package_id"])
    operation_id = create_target_delete_operation(
        job_db,
        SOURCE_WS,
        package["package_id"],
        TARGET_WS,
        expected_generation=1,
        requested_by="target-editor",
        idempotency_key="failure-recovery",
    )
    pending = job_db.get_package_lifecycle_operation(SOURCE_WS, package["package_id"], operation_id)
    assert pending["status"] == "pending"
    assert pending["pending_count"] == 2

    import server.app.jobs.queries.package_lifecycle as queries

    original = queries.release_package_storage_key_tx
    calls = 0

    def fail_once(conn, key):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("injected release crash")
        return original(conn, key)

    monkeypatch.setattr(queries, "release_package_storage_key_tx", fail_once)
    failed = job_db.release_package_lifecycle_operation(operation_id)
    assert failed["status"] == "failed"
    assert failed["failed_count"] == 1
    assert failed["releases"][0]["error_code"] == "RuntimeError"
    monkeypatch.setattr(queries, "release_package_storage_key_tx", original)

    recovered = job_db.release_package_lifecycle_operation(operation_id)
    assert recovered["status"] == "completed"
    assert recovered["released_count"] == 2
    assert recovered["failed_count"] == 0
    with job_db.read() as conn:
        target = conn.execute(
            "select status, generation from package_share_targets where source_package_id=%s",
            (package["package_id"],),
        ).fetchone()
        assert (target["status"], target["generation"]) == ("deleted", 2)


def test_cross_workspace_delete_cannot_release_target(job_db, settings) -> None:
    storage = FakeObjectStorage()
    package, _jobs, _ = ready_package(job_db, settings, storage, [b"isolated"])
    share(share_service(job_db, storage), package["package_id"])
    with pytest.raises(NotFoundError):
        create_target_delete_operation(
            job_db,
            "another-source",
            package["package_id"],
            TARGET_WS,
            expected_generation=1,
            requested_by="attacker",
            idempotency_key="cross-workspace",
        )
    with pytest.raises(NotFoundError):
        create_target_delete_operation(
            job_db,
            SOURCE_WS,
            package["package_id"],
            "another-target",
            expected_generation=1,
            requested_by="attacker",
            idempotency_key="cross-workspace",
        )
    assert len(materials(job_db)) == 2
