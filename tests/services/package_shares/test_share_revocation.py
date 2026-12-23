from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from server.app.jobs.queries.package_share_lifecycle import PackageShareLifecycleQueries
from server.app.services.job_errors import ConflictError
from tests.fakes.storage import FakeObjectStorage
from tests.services.package_shares.helpers import (
    SOURCE_WS,
    TARGET_WS,
    materials,
    ready_package,
    share_service,
)


def _revoke(job_db, package_id: int, expected_generation: int = 1) -> None:
    admin = job_db.get_user_credentials("share-lifecycle-admin") or job_db.create_user(
        "share-lifecycle-admin", role="admin"
    )
    queries = PackageShareLifecycleQueries(job_db)
    operation, _ = queries.create_revoke_operation(
        SOURCE_WS,
        package_id,
        TARGET_WS,
        expected_generation=expected_generation,
        requested_by=str(admin["id"]),
        idempotency_key=f"share-revoke-{package_id}-{expected_generation}",
        ttl_seconds=3600,
    )
    outcome, _ = queries.confirm_revoke(
        SOURCE_WS,
        package_id,
        str(operation["id"]),
        expected_payload_hash=str(operation["payload_hash"]),
        expected_version=int(operation["version"]),
        confirmation_key=f"share-confirm-{package_id}-{expected_generation}",
        confirmer=admin,
    )
    assert outcome == "confirmed"


def _target(job_db, package_id: int):
    with job_db.read() as conn:
        row = conn.execute(
            "select * from package_share_targets where source_package_id=%s", (package_id,)
        ).fetchone()
    assert row is not None
    return dict(row)


def _wait_for_target_lock_waiter(job_db) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with job_db.read() as conn:
            row = conn.execute(
                """
                select count(*) as n from pg_stat_activity
                where datname=current_database() and pid<>pg_backend_pid()
                  and wait_event_type='Lock' and query ilike '%package_share_targets%'
                """
            ).fetchone()
        if int(row["n"]):
            return
        time.sleep(0.02)
    raise AssertionError("revoke did not wait for the publication's target row lock")


def _share_failed_after_revoke(job_db, settings, monkeypatch):
    storage = FakeObjectStorage()
    package, _jobs, _ = ready_package(job_db, settings, storage, [b"revoke-during-copy"])
    service = share_service(job_db, storage)
    import server.app.services.package_shares.service as module

    original = module.copy_material_objects
    copy_started = Event()
    finish_copy = Event()

    def blocked_copy(*args):
        copy_started.set()
        assert finish_copy.wait(timeout=10)
        return original(*args)

    monkeypatch.setattr(module, "copy_material_objects", blocked_copy)
    with ThreadPoolExecutor(max_workers=2) as pool:
        sharing = pool.submit(
            service.share,
            SOURCE_WS,
            int(package["package_id"]),
            target_workspace_id=TARGET_WS,
            idempotency_key="copy-revoked-share",
            created_by="user:test",
        )
        assert copy_started.wait(timeout=10)
        _revoke(job_db, int(package["package_id"]))
        finish_copy.set()
        with pytest.raises(ConflictError, match="authorization is revoked"):
            sharing.result(timeout=10)
    return storage, service, int(package["package_id"])


def test_revoke_during_copy_rolls_back_publication_without_touching_copy_history(
    job_db, settings, monkeypatch
) -> None:
    _storage, _service, package_id = _share_failed_after_revoke(job_db, settings, monkeypatch)

    with job_db.read() as conn:
        share = conn.execute("select * from package_shares").fetchone()
        bundle_count = conn.execute("select count(*) as n from material_bundles").fetchone()["n"]
    assert share["status"] == "failed"
    assert share["generation"] == 1
    assert share["target_generation"] == 1
    assert share["error_code"] == "publication_failed"
    assert materials(job_db) == []
    assert bundle_count == 0
    target = _target(job_db, package_id)
    assert (target["status"], target["generation"]) == ("revoked", 2)


def test_failed_same_key_retry_cannot_inherit_explicit_new_share_generation(
    job_db, settings, monkeypatch
) -> None:
    storage, service, package_id = _share_failed_after_revoke(job_db, settings, monkeypatch)
    explicit = service.share(
        SOURCE_WS,
        package_id,
        target_workspace_id=TARGET_WS,
        idempotency_key="explicit-ready-after-revoke",
        created_by="user:test",
    )
    assert explicit["status"] == "ready"
    assert _target(job_db, package_id)["generation"] == 3
    published_materials = len(materials(job_db))

    with pytest.raises(ConflictError, match="create a new Share explicitly"):
        service.share(
            SOURCE_WS,
            package_id,
            target_workspace_id=TARGET_WS,
            idempotency_key="copy-revoked-share",
            created_by="user:test",
        )

    assert len(materials(job_db)) == published_materials
    target = _target(job_db, package_id)
    assert (target["status"], target["generation"]) == ("active", 3)
    with job_db.read() as conn:
        old = conn.execute(
            "select status, target_generation from package_shares where id<>%s", (explicit["id"],)
        ).fetchone()
    assert (old["status"], old["target_generation"]) == ("failed", 1)


def test_publication_before_revoke_commits_ready_then_revocation(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    package, _jobs, _ = ready_package(job_db, settings, storage, [b"publish-before-revoke"])
    service = share_service(job_db, storage)
    import server.app.jobs.queries.package_shares as query_module

    original = query_module.publish_material_intents_tx
    publish_locked = Event()
    allow_publish = Event()
    revoke_started = Event()

    def blocked_publish(*args, **kwargs):
        publish_locked.set()
        assert allow_publish.wait(timeout=10)
        return original(*args, **kwargs)

    monkeypatch.setattr(query_module, "publish_material_intents_tx", blocked_publish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        sharing = pool.submit(
            service.share,
            SOURCE_WS,
            int(package["package_id"]),
            target_workspace_id=TARGET_WS,
            idempotency_key="publish-then-revoke",
            created_by="user:test",
        )
        assert publish_locked.wait(timeout=10)

        def revoke():
            revoke_started.set()
            _revoke(job_db, int(package["package_id"]))

        revoking = pool.submit(revoke)
        assert revoke_started.wait(timeout=10)
        _wait_for_target_lock_waiter(job_db)
        allow_publish.set()
        receipt = sharing.result(timeout=10)
        revoking.result(timeout=10)

    assert receipt["status"] == "ready"
    target = _target(job_db, int(package["package_id"]))
    assert (target["status"], target["generation"]) == ("revoked", 2)
    with job_db.read() as conn:
        stored = conn.execute(
            "select status, target_generation from package_shares where id=%s", (receipt["id"],)
        ).fetchone()
    assert (stored["status"], stored["target_generation"]) == ("ready", 1)
