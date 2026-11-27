from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from botocore.exceptions import ClientError

from server.app.services.job_errors import ConflictError
from server.app.services.package_shares import PackageShareCopyError
from tests.fakes.storage import FakeObjectStorage
from tests.services.package_shares.helpers import (
    SOURCE_WS,
    TARGET_WS,
    materials,
    ready_package,
    share,
    share_row,
    share_service,
)


def _assert_failed_without_target(job_db, share_id: str, expected_code: str) -> None:
    row = share_row(job_db, share_id)
    assert row["status"] == "failed"
    assert row["error_code"] == expected_code
    assert materials(job_db) == []
    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from material_bundles").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from material_provenances").fetchone()["n"] == 0


def test_destination_hash_mismatch_is_failed_and_fully_cleaned(job_db, settings) -> None:
    storage = FakeObjectStorage()
    package, _, _ = ready_package(job_db, settings, storage, [b"alpha"])
    source = job_db.list_release_package_items(package["package_id"], ready_only=True)[0]
    storage.objects[source["storage_key"]] = b"xxxxx"
    service = share_service(job_db, storage)

    with pytest.raises(PackageShareCopyError) as caught:
        share(service, package["package_id"])

    assert caught.value.code == "destination_hash_mismatch"
    with job_db.read() as conn:
        share_id = conn.execute("select id from package_shares").fetchone()["id"]
    _assert_failed_without_target(job_db, share_id, "destination_hash_mismatch")
    assert not [key for key in storage.objects if key.startswith(f"{TARGET_WS}/")]


def test_destination_size_and_source_etag_mismatch_fail_closed(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    package, _, _ = ready_package(job_db, settings, storage, [b"alpha"])
    service = share_service(job_db, storage)
    real_copy = storage.copy_object

    def wrong_size(_source, destination, source_etag=""):
        storage.objects[destination] = b"wrong-size"

    monkeypatch.setattr(storage, "copy_object", wrong_size)
    with pytest.raises(PackageShareCopyError) as caught:
        share(service, package["package_id"], key="bad-size")
    assert caught.value.code == "destination_size_mismatch"

    def wrong_etag(source, destination, source_etag=""):
        real_copy(source, destination, source_etag="0" * 32)

    monkeypatch.setattr(storage, "copy_object", wrong_etag)
    with pytest.raises(PackageShareCopyError) as caught:
        share(service, package["package_id"], key="bad-etag")
    assert caught.value.code == "source_precondition_failed"
    assert not [key for key in storage.objects if key.startswith(f"{TARGET_WS}/")]


def test_kth_copy_failure_cleans_prior_attempts_and_retries_new_generation(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    package, _, _ = ready_package(job_db, settings, storage, [b"one", b"two", b"three"])
    service = share_service(job_db, storage)
    real_copy = storage.copy_object
    calls = 0

    def fail_second(source, destination, source_etag=""):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ClientError({"Error": {"Code": "InternalError"}}, "CopyObject")
        real_copy(source, destination, source_etag=source_etag)

    monkeypatch.setattr(storage, "copy_object", fail_second)
    with pytest.raises(PackageShareCopyError):
        share(service, package["package_id"])
    share_id = share_row_id(job_db)
    _assert_failed_without_target(job_db, share_id, "copy_failed")
    assert not [key for key in storage.objects if key.startswith(f"{TARGET_WS}/")]

    monkeypatch.setattr(storage, "copy_object", real_copy)
    receipt = share(service, package["package_id"])
    assert receipt["id"] == share_id
    assert receipt["generation"] == 2
    assert receipt["status"] == "ready"
    with job_db.read() as conn:
        generations = conn.execute(
            "select generation, count(*) as n from package_share_items group by generation"
            " order by generation"
        ).fetchall()
    assert [(row["generation"], row["n"]) for row in generations] == [(1, 4), (2, 4)]


def share_row_id(job_db) -> str:
    with job_db.read() as conn:
        return str(conn.execute("select id from package_shares").fetchone()["id"])


def test_cleanup_failure_is_reported_and_never_publishes(job_db, settings, monkeypatch) -> None:
    storage = FakeObjectStorage()
    package, _, _ = ready_package(job_db, settings, storage, [b"one", b"two"])
    service = share_service(job_db, storage)

    def fail_copy(*_args, **_kwargs):
        raise ClientError({"Error": {"Code": "InternalError"}}, "CopyObject")

    monkeypatch.setattr(storage, "copy_object", fail_copy)
    storage.fail_deletes = True
    with pytest.raises(PackageShareCopyError) as caught:
        share(service, package["package_id"])
    assert "cleanup failures: 1" in caught.value.detail
    _assert_failed_without_target(job_db, share_row_id(job_db), "copy_failed")


def test_manifest_write_failure_cleans_already_verified_artifact_copies(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    package, _, _ = ready_package(job_db, settings, storage, [b"manifest-failure"])
    service = share_service(job_db, storage)
    import importlib

    module = importlib.import_module("server.app.services.material_copy_publish")

    def fail_manifest(*_args):
        raise ConnectionError("manifest PUT failed")

    monkeypatch.setattr(module, "put_material_object", fail_manifest)
    with pytest.raises(PackageShareCopyError) as caught:
        share(service, package["package_id"])

    assert caught.value.code == "verification_failed"
    _assert_failed_without_target(job_db, share_row_id(job_db), "verification_failed")
    assert not [key for key in storage.objects if key.startswith(f"{TARGET_WS}/")]


def test_commit_unknown_after_actual_commit_replays_ready_without_recopy(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    package, _, _ = ready_package(job_db, settings, storage, [b"commit-unknown"])
    service = share_service(job_db, storage)
    original = service._queries.publish

    def crash_after_commit(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("lost commit acknowledgement")

    monkeypatch.setattr(service._queries, "publish", crash_after_commit)
    with pytest.raises(RuntimeError, match="lost commit"):
        share(service, package["package_id"])
    share_id = share_row_id(job_db)
    assert share_row(job_db, share_id)["status"] == "ready"
    assert len(materials(job_db)) == 2
    copies = list(storage.copy_calls)

    monkeypatch.setattr(service._queries, "publish", original)
    receipt = share(service, package["package_id"])
    assert receipt["id"] == share_id
    assert receipt["status"] == "ready"
    assert storage.copy_calls == copies
    assert len(materials(job_db)) == 2


def test_commit_unknown_before_commit_cleans_and_retries(job_db, settings, monkeypatch) -> None:
    storage = FakeObjectStorage()
    package, _, _ = ready_package(job_db, settings, storage, [b"rollback"])
    service = share_service(job_db, storage)
    original = service._queries.publish

    def crash_before_commit(*_args, **_kwargs):
        raise RuntimeError("connection dropped before commit")

    monkeypatch.setattr(service._queries, "publish", crash_before_commit)
    with pytest.raises(RuntimeError, match="before commit"):
        share(service, package["package_id"])
    share_id = share_row_id(job_db)
    _assert_failed_without_target(job_db, share_id, "publication_failed")

    monkeypatch.setattr(service._queries, "publish", original)
    receipt = share(service, package["package_id"])
    assert receipt["generation"] == 2
    assert len(materials(job_db)) == 2


def test_retry_reclaims_abandoned_prior_generation_intents_and_objects(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    package, _, _ = ready_package(job_db, settings, storage, [b"abandoned"])
    service = share_service(job_db, storage)
    original_publish = service._queries.publish
    import importlib

    module = importlib.import_module("server.app.services.package_shares.service")
    original_release = module.release_material_copy_intents

    def crash_before_commit(*_args, **_kwargs):
        raise RuntimeError("process lost before publication")

    monkeypatch.setattr(service._queries, "publish", crash_before_commit)
    monkeypatch.setattr(module, "release_material_copy_intents", lambda *_args: None)
    with pytest.raises(RuntimeError, match="process lost"):
        share(service, package["package_id"])
    old_keys = {row["storage_key"] for row in materials(job_db)}
    assert len(old_keys) == 2
    assert all(key in storage.objects for key in old_keys)

    monkeypatch.setattr(service._queries, "publish", original_publish)
    monkeypatch.setattr(module, "release_material_copy_intents", original_release)
    receipt = share(service, package["package_id"])

    assert receipt["generation"] == 2
    assert all(key not in storage.objects for key in old_keys)
    assert all(row["status"] == "ready" for row in materials(job_db))


def test_publish_source_lock_serializes_share_before_cancel(job_db, settings, monkeypatch) -> None:
    storage = FakeObjectStorage()
    package, _, package_service = ready_package(job_db, settings, storage, [b"share-before-cancel"])
    service = share_service(job_db, storage)
    import importlib

    module = importlib.import_module("server.app.jobs.queries.package_shares")
    original_publish = module.publish_material_intents_tx
    publish_locked = Event()
    finish_publish = Event()
    cancel_attempted = Event()

    def blocked_publish(*args, **kwargs):
        publish_locked.set()
        assert finish_publish.wait(timeout=10)
        return original_publish(*args, **kwargs)

    original_cancel = job_db.cancel_release_package

    def marked_cancel(package_id):
        cancel_attempted.set()
        return original_cancel(package_id)

    monkeypatch.setattr(module, "publish_material_intents_tx", blocked_publish)
    monkeypatch.setattr(job_db, "cancel_release_package", marked_cancel)
    with ThreadPoolExecutor(max_workers=2) as pool:
        sharing = pool.submit(share, service, package["package_id"])
        assert publish_locked.wait(timeout=10)
        cancelling = pool.submit(package_service.builder.cancel, SOURCE_WS, package["package_id"])
        assert cancel_attempted.wait(timeout=10)
        assert not cancelling.done()
        finish_publish.set()
        receipt = sharing.result(timeout=10)
        cancelling.result(timeout=10)

    assert receipt["status"] == "ready"
    assert job_db.get_workspace_package(SOURCE_WS, package["package_id"])["status"] == "cancelled"
    assert service.get(SOURCE_WS, package["package_id"], receipt["id"]) == receipt
    assert len(materials(job_db)) == 2


def test_concurrent_same_key_has_one_owner_and_one_target_set(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    package, _, _ = ready_package(job_db, settings, storage, [b"concurrent"])
    service = share_service(job_db, storage)
    import importlib

    module = importlib.import_module("server.app.services.package_shares.service")
    original = module.copy_material_objects
    entered = Event()
    finish = Event()

    def blocked(*args):
        entered.set()
        assert finish.wait(timeout=10)
        return original(*args)

    monkeypatch.setattr(module, "copy_material_objects", blocked)
    with ThreadPoolExecutor(max_workers=2) as pool:
        owner = pool.submit(share, service, package["package_id"])
        assert entered.wait(timeout=10)
        waiter = pool.submit(share, service, package["package_id"])
        waiting_receipt = waiter.result(timeout=10)
        assert waiting_receipt["status"] == "copying"
        finish.set()
        ready_receipt = owner.result(timeout=10)
    assert ready_receipt["id"] == waiting_receipt["id"]
    assert (
        service.get("package-share-source", package["package_id"], ready_receipt["id"])["status"]
        == "ready"
    )
    assert len(materials(job_db)) == 2
    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from package_shares").fetchone()["n"] == 1
        assert conn.execute("select count(*) as n from material_bundles").fetchone()["n"] == 1


def test_concurrent_distinct_keys_dedup_hash_but_keep_both_provenances(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    package, _, _ = ready_package(job_db, settings, storage, [b"concurrent-dedup"])
    service = share_service(job_db, storage)
    import importlib

    module = importlib.import_module("server.app.services.package_shares.service")
    original = module.copy_material_objects
    rendezvous = Barrier(2)

    def synchronized(*args):
        rendezvous.wait(timeout=10)
        return original(*args)

    monkeypatch.setattr(module, "copy_material_objects", synchronized)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(share, service, package["package_id"], key="distinct-a")
        second = pool.submit(share, service, package["package_id"], key="distinct-b")
        receipts = [first.result(timeout=10), second.result(timeout=10)]

    assert all(receipt["status"] == "ready" for receipt in receipts)
    artifact = next(row for row in materials(job_db) if row["content_type"] != "application/json")
    assert len([row for row in materials(job_db) if row["content_type"] != "application/json"]) == 1
    with job_db.read() as conn:
        members = conn.execute("select material_id from material_bundle_members").fetchall()
    assert {row["material_id"] for row in members} == {artifact["id"]}
    provenance = service.provenance(TARGET_WS, artifact["id"])
    assert {row["operation_id"] for row in provenance} == {row["id"] for row in receipts}
    assert len(provenance) == 2


def test_same_key_different_fingerprint_is_conflict(job_db, settings) -> None:
    storage = FakeObjectStorage()
    package, _, _ = ready_package(job_db, settings, storage, [b"fingerprint"])
    job_db.create_workspace("package-share-other-target")
    service = share_service(job_db, storage)
    share(service, package["package_id"])

    with pytest.raises(ConflictError, match="different share"):
        share(
            service,
            package["package_id"],
            target_workspace_id="package-share-other-target",
        )
