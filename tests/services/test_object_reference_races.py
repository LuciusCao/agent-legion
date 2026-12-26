from __future__ import annotations

import threading

import pytest

from server.app.db.connection import connect_database
from server.app.jobs.queries.object_reference_roots import ObjectReferenceRoots
from server.app.jobs.queries.package_shares import lock_shareable_package_tx
from server.app.jobs.queries.shared_resources.creation import (
    insert_resource_intent_tx,
    mark_version_failed_tx,
    restart_version_attempt_tx,
)
from server.app.jobs.queries.shared_resources.source import load_source_snapshot_tx
from server.app.services.job_errors import ConflictError, NotFoundError
from server.app.services.materials import MaterialsService
from tests.db.object_reference_roots import roots_testlib as seed
from tests.fakes.storage import FakeObjectStorage
from tests.helpers.pg_waits import backend_pid, wait_until_blocked_by


class _BlockingDeleteStorage(FakeObjectStorage):
    def __init__(self, *, key: str) -> None:
        super().__init__(objects={key: b"source"})
        self.entered = threading.Event()
        self.allow = threading.Event()

    def delete_object(self, key: str) -> None:
        self.entered.set()
        assert self.allow.wait(timeout=15)
        super().delete_object(key)


def test_material_delete_and_shared_intent_serialize_before_object_removal(
    job_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    material_id = "source-material"
    key = "roots-ws/hash/v2g0/m_source/source.txt"
    with job_db.write() as conn:
        seed.seed_base(conn)
        conn.execute(
            "insert into materials(id, workspace_id, content_hash, filename, storage_key, status)"
            " values (%s, %s, %s, 'source.txt', %s, 'ready')",
            (material_id, seed.WS, "a" * 64, key),
        )
        snapshot = load_source_snapshot_tx(conn, seed.WS, "material", material_id)
    assert snapshot is not None
    storage = _BlockingDeleteStorage(key=key)
    service = MaterialsService(job_db, storage)
    delete_pid: list[int] = []
    original_probe = ObjectReferenceRoots.existing_tx

    def probe_with_pid(self, conn, storage_keys, ignored_material_ids=()):
        if not delete_pid:
            delete_pid.append(int(conn.execute("select pg_backend_pid() as pid").fetchone()["pid"]))
        return original_probe(self, conn, storage_keys, ignored_material_ids)

    monkeypatch.setattr(ObjectReferenceRoots, "existing_tx", probe_with_pid)
    delete_errors: list[Exception] = []
    intent_errors: list[Exception] = []

    def delete() -> None:
        try:
            service.delete(seed.WS, material_id)
        except Exception as exc:
            delete_errors.append(exc)

    def create_intent() -> None:
        try:
            with job_db.write() as conn:
                insert_resource_intent_tx(
                    conn,
                    workspace_id=seed.WS,
                    name="racing shared resource",
                    token="racing-token",
                    request_hash="request",
                    manifest_hash="manifest",
                    source_snapshot=snapshot,
                    created_by="actor",
                )
        except Exception as exc:
            intent_errors.append(exc)

    delete_thread = threading.Thread(target=delete)
    delete_thread.start()
    assert storage.entered.wait(timeout=15)
    assert delete_pid
    intent_thread = threading.Thread(target=create_intent)
    intent_thread.start()
    wait_until_blocked_by(delete_pid[0], thread=intent_thread)
    storage.allow.set()
    delete_thread.join(timeout=15)
    intent_thread.join(timeout=15)

    assert not delete_thread.is_alive()
    assert not intent_thread.is_alive()
    assert delete_errors == []
    assert len(intent_errors) == 1 and isinstance(intent_errors[0], ConflictError)
    assert key not in storage.objects
    with job_db.read() as conn:
        assert conn.execute("select 1 from shared_resources").fetchone() is None


def test_shared_copy_retry_rechecks_source_before_creating_temporary_root(job_db) -> None:
    material_id = "source-material"
    key = "roots-ws/hash/v2g0/m_source/source.txt"
    with job_db.write() as conn:
        seed.seed_base(conn)
        conn.execute(
            "insert into materials(id, workspace_id, content_hash, filename, storage_key, status)"
            " values (%s, %s, %s, 'source.txt', %s, 'ready')",
            (material_id, seed.WS, "a" * 64, key),
        )
        snapshot = load_source_snapshot_tx(conn, seed.WS, "material", material_id)
        assert snapshot is not None
        intent = insert_resource_intent_tx(
            conn,
            workspace_id=seed.WS,
            name="retry shared resource",
            token="retry-token",
            request_hash="request",
            manifest_hash="manifest",
            source_snapshot=snapshot,
            created_by="actor",
        )
        version_id = str(intent["version"]["id"])
        mark_version_failed_tx(conn, version_id, 0, "copy_failed", "injected")
        conn.execute("delete from materials where id=%s", (material_id,))

    with pytest.raises(ConflictError, match="before retry"), job_db.write() as conn:
        restart_version_attempt_tx(conn, version_id)
    with job_db.read() as conn:
        version = conn.execute(
            "select status, copy_generation from shared_resource_versions where id=%s",
            (version_id,),
        ).fetchone()
    assert version is not None
    assert (version["status"], version["copy_generation"]) == ("failed", 0)


def test_package_share_claim_source_lock_rechecks_after_package_delete(job_db) -> None:
    with job_db.write() as conn:
        package_id, _ = seed.seed_release_item(
            conn,
            package_status="ready",
            item_status="ready",
            source_key="",
            target_key="release-packages/roots-ws/1/item/raw",
        )
        conn.execute(
            "update workspace_packages set package_manifest_hash='manifest' where id=%s",
            (package_id,),
        )
    holder = connect_database(job_db.dsn_identity)
    outcome: list[str] = []
    try:
        with holder:
            holder.execute(
                "select id from workspace_packages where id=%s for update", (package_id,)
            )

            def claim() -> None:
                try:
                    with job_db.write() as conn:
                        lock_shareable_package_tx(conn, seed.WS, package_id, "manifest")
                    outcome.append("claimed")
                except NotFoundError:
                    outcome.append("not-found")

            thread = threading.Thread(target=claim)
            thread.start()
            wait_until_blocked_by(backend_pid(holder), thread=thread)
            holder.execute("delete from workspace_packages where id=%s", (package_id,))
        thread.join(timeout=15)
    finally:
        holder.close()

    assert not thread.is_alive()
    assert outcome == ["not-found"]
