from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from server.app.executors.leases import ExecutorLeaseRepository
from server.app.services import s3_jobs_gc
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.job_artifact_versions import discard_superseded_objects
from server.app.services.job_deletion import JobDeletionService
from server.app.services.material_ttl import collect_expired_materials
from server.app.services.materials import MaterialInUseError, MaterialsService
from server.app.services.release_package_objects import ReleasePackageObjectService
from server.app.services.rerun_artifact_cleanup import delete_rerun_artifact_objects
from server.app.services.s3_gc_runner import run_gc
from tests.db.node_memo import memo_testlib as memo_seed
from tests.db.object_reference_roots import roots_testlib as seed
from tests.fakes.storage import FakeObjectStorage


class _BatchStorage(FakeObjectStorage):
    def delete_objects(self, Bucket: str, Delete: dict) -> dict:
        for item in Delete["Objects"]:
            self.delete_object(item["Key"])
        return {"Errors": []}


def _entry(key: str) -> s3_jobs_gc.ObjectEntry:
    return s3_jobs_gc.ObjectEntry(
        key=key,
        last_modified=datetime.now(UTC) - timedelta(hours=72),
        size_bytes=1,
    )


def _version_key(suffix: str) -> str:
    attempt = suffix if len(suffix) == 32 else suffix * 32
    return f"jobs/roots-ws/roots-job/.v/{attempt}/out.json"


def _apply(
    storage: _BatchStorage,
    entries: list[s3_jobs_gc.ObjectEntry],
    job_db,
    *,
    scan_key_exists=None,
):
    def lister(prefix: str):
        yield from (entry for entry in entries if entry.key.startswith(prefix))

    return run_gc(
        lister,
        scan_key_exists or job_db.scan_object_storage_keys,
        apply=True,
        client=storage,
        bucket="bucket",
        revalidate=job_db.existing_object_storage_keys,
        revalidate_tx=job_db.existing_object_storage_keys_tx,
        authority_guard=job_db.authority_delete_guard,
    )


def test_s3_apply_fresh_revalidate_covers_derived_and_active_staging_roots(job_db) -> None:
    protected_release = _version_key("169c" * 8)
    protected_staging = f"jobs-staging/{seed.WS}/{seed.JOB_ID}/exec-active/out.json"
    orphan = _version_key("169b" * 8)
    terminal_staging = f"jobs-staging/{seed.WS}/{seed.JOB_ID}/exec-done/out.json"
    with job_db.write() as conn:
        seed.seed_release_item(conn, source_key=protected_release)
        seed.seed_request_staging(conn, state="claimed", execution_id="exec-active")
        seed.seed_request_staging(conn, state="done", execution_id="exec-done")
    storage = _BatchStorage(
        objects={
            key: b"x" for key in (protected_release, protected_staging, orphan, terminal_staging)
        }
    )
    entries = [
        _entry(protected_release),
        _entry(orphan),
        _entry(protected_staging),
        _entry(terminal_staging),
    ]

    result = _apply(storage, entries, job_db, scan_key_exists=lambda keys: set())

    assert (
        sum(totals.objects for _, reason, totals in result.cells("apply") if reason == "deleted")
        == 2
    )
    assert (
        sum(totals.objects for _, reason, totals in result.cells("apply") if reason == "referenced")
        == 2
    )
    assert set(storage.objects) == {protected_release, protected_staging}
    assert set(storage.deleted) == {orphan, terminal_staging}


def test_s3_fresh_revalidate_covers_memo_root_and_eviction_releases_it(job_db) -> None:
    with job_db.write() as conn:
        run_id, objects = memo_seed.seed_source(conn)
    entry = job_db.create_node_memo_entry(**memo_seed.entry_kwargs(run_id, objects))
    key = objects[0]["storage_key"]
    with job_db.write() as conn:
        conn.execute("delete from jobs where id=%s", (memo_seed.JOB_ID,))
    storage = _BatchStorage(objects={key: b"source"})
    entries = [_entry(key)]

    result = _apply(storage, entries, job_db, scan_key_exists=lambda keys: set())

    assert result.stat("authority", "referenced", phase="apply").objects == 1
    assert key in storage.objects
    assert job_db.evict_node_memo_entry(memo_seed.WS, entry["id"])
    result = _apply(storage, entries, job_db)
    assert result.stat("authority", "deleted", phase="apply").objects == 1
    assert key not in storage.objects


def test_supersede_cleanup_defers_live_memo_source_until_ref_release(job_db) -> None:
    with job_db.write() as conn:
        run_id, objects = memo_seed.seed_source(conn)
    entry = job_db.create_node_memo_entry(**memo_seed.entry_kwargs(run_id, objects))
    key = objects[0]["storage_key"]
    with job_db.write() as conn:
        conn.execute("delete from job_artifacts where job_id=%s", (memo_seed.JOB_ID,))
    storage = _BatchStorage(objects={key: b"source"})
    store = JobArtifactObjectStore(job_db, storage)

    discard_superseded_objects(store, [key], memo_seed.JOB_ID)
    assert key in storage.objects

    assert job_db.evict_node_memo_entry(memo_seed.WS, entry["id"])
    discard_superseded_objects(store, [key], memo_seed.JOB_ID)
    assert key not in storage.objects


def test_rerun_and_supersede_cleanup_defer_only_live_derived_sources(job_db) -> None:
    protected = _version_key("a")
    orphan = _version_key("b")
    with job_db.write() as conn:
        package_id, item_id = seed.seed_release_item(conn, source_key=protected)
    storage = _BatchStorage(objects={protected: b"source", orphan: b"orphan"})
    store = JobArtifactObjectStore(job_db, storage)
    rows = [{"storage_key": protected}, {"storage_key": orphan}]

    delete_rerun_artifact_objects(store, rows, seed.JOB_ID, "rerun")
    discard_superseded_objects(store, [protected], seed.JOB_ID)

    assert protected in storage.objects
    assert orphan not in storage.objects
    with job_db.write() as conn:
        conn.execute("update workspace_packages set status='failed' where id=%s", (package_id,))
        conn.execute("update release_package_items set status='failed' where id=%s", (item_id,))

    discard_superseded_objects(store, [protected], seed.JOB_ID)
    assert protected not in storage.objects


def test_job_deletion_succeeds_while_pending_release_source_is_deferred(job_db, settings) -> None:
    source = _version_key("c")
    with job_db.write() as conn:
        package_id, item_id = seed.seed_release_item(conn, source_key=source)
        conn.execute(
            "insert into job_artifacts(job_id, node_key, name, storage_key, size_bytes)"
            " values (%s, 'node', 'out.json', %s, 1)",
            (seed.JOB_ID, source),
        )
        conn.execute("update jobs set status='completed' where id=%s", (seed.JOB_ID,))
    storage = _BatchStorage(objects={source: b"source"})
    store = JobArtifactObjectStore(job_db, storage)
    service = JobDeletionService(
        job_db,
        ExecutorLeaseRepository(job_db, data_dir=settings.data_dir),
        settings,
        object_store=store,
    )

    result = service.delete(seed.WS, seed.JOB_ID)

    assert result["status"] == "succeeded"
    assert job_db.get_job(seed.JOB_ID) is None
    assert source in storage.objects
    with job_db.write() as conn:
        conn.execute("update workspace_packages set status='failed' where id=%s", (package_id,))
        conn.execute("update release_package_items set status='failed' where id=%s", (item_id,))
    store.delete_objects([{"storage_key": source}])
    assert source not in storage.objects


def test_material_delete_and_ttl_resume_after_shared_copy_releases_source(job_db) -> None:
    material_id = "source-material"
    source = "roots-ws/hash/v2g0/m_source/source.txt"
    with job_db.write() as conn:
        version_id, _ = seed.seed_shared_version(conn, source_key=source)
        conn.execute(
            "insert into materials(id, workspace_id, storage_key, status, expires_at)"
            " values (%s, %s, %s, 'expired', current_timestamp - interval '1 hour')",
            (material_id, seed.WS, source),
        )
    storage = _BatchStorage(objects={source: b"source"})
    service = MaterialsService(job_db, storage)

    with pytest.raises(MaterialInUseError):
        service.delete(seed.WS, material_id)
    assert collect_expired_materials(job_db, storage, grace_seconds=0) == 0
    assert source in storage.objects
    assert service.get(seed.WS, material_id)["id"] == material_id

    with job_db.write() as conn:
        conn.execute(
            "update shared_resource_versions set status='ready' where id=%s", (version_id,)
        )
    assert collect_expired_materials(job_db, storage, grace_seconds=0) == 1
    assert source not in storage.objects

    with job_db.write() as conn:
        conn.execute(
            "insert into materials(id, workspace_id, storage_key, status)"
            " values (%s, %s, %s, 'ready')",
            (material_id, seed.WS, source),
        )
    storage.objects[source] = b"source"
    service.delete(seed.WS, material_id)
    assert source not in storage.objects


def test_package_delete_defers_copying_share_source_but_not_owner_cleanup(job_db, settings) -> None:
    target = "release-packages/roots-ws/1/item/raw"
    with job_db.write() as conn:
        package_id, _ = seed.seed_release_item(
            conn,
            package_status="ready",
            item_status="ready",
            source_key="",
            target_key=target,
        )
        share_id = seed.seed_package_share(
            conn,
            source_key=target,
            source_package_id=package_id,
            base=False,
        )
    storage = _BatchStorage(objects={target: b"snapshot"})
    store = JobArtifactObjectStore(job_db, storage)
    objects = ReleasePackageObjectService(settings, store)

    objects.delete_package_objects([target])
    assert target in storage.objects

    with job_db.write() as conn:
        conn.execute("update package_shares set status='failed' where id=%s", (share_id,))
    objects._delete_quietly([target])
    assert target not in storage.objects

    storage.objects[target] = b"package-delete"
    with job_db.write() as conn:
        conn.execute("delete from workspace_packages where id=%s", (package_id,))
    objects.delete_package_objects([target])
    assert target not in storage.objects


def test_s3_scan_and_apply_use_fresh_root_state_not_scan_snapshot(job_db) -> None:
    source = _version_key("169a" * 8)
    storage = _BatchStorage(objects={source: b"source"})
    entries = [_entry(source)]
    with job_db.write() as conn:
        package_id, item_id = seed.seed_release_item(conn, source_key=source)

    result = _apply(storage, entries, job_db)
    assert result.stat("authority", "referenced").objects == 1
    assert source in storage.objects

    with job_db.write() as conn:
        conn.execute("update workspace_packages set status='cancelled' where id=%s", (package_id,))
        conn.execute("update release_package_items set status='cancelled' where id=%s", (item_id,))
    result = _apply(storage, entries, job_db)
    assert result.stat("authority", "deleted", phase="apply").objects == 1
    assert source not in storage.objects
