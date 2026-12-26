from __future__ import annotations

from datetime import UTC, datetime, timedelta

from server.app.services.s3_gc_runner import run_gc
from server.app.services.s3_jobs_gc import ObjectEntry
from tests.db.object_reference_roots import roots_testlib as seed
from tests.fakes.storage import FakeObjectStorage


class _BatchStorage(FakeObjectStorage):
    def __init__(self, keys: list[str]) -> None:
        super().__init__(objects={key: b"x" for key in keys})
        self.batches: list[list[str]] = []

    def delete_objects(self, Bucket: str, Delete: dict) -> dict:
        keys = [item["Key"] for item in Delete["Objects"]]
        self.batches.append(keys)
        for key in keys:
            self.delete_object(key)
        return {"Errors": []}


def _entry(key: str) -> ObjectEntry:
    return ObjectEntry(key, datetime.now(UTC) - timedelta(hours=72), 1)


def _lister(entries: list[ObjectEntry]):
    def list_prefix(prefix: str):
        yield from (entry for entry in entries if entry.key.startswith(prefix))

    return list_prefix


def _run(storage: _BatchStorage, entries: list[ObjectEntry], job_db, *, apply: bool):
    return run_gc(
        _lister(entries),
        job_db.scan_object_storage_keys,
        apply=apply,
        client=storage,
        bucket="bucket",
        revalidate=job_db.existing_object_storage_keys,
        revalidate_tx=job_db.existing_object_storage_keys_tx,
        authority_guard=job_db.authority_delete_guard,
    )


def test_all_roots_survive_apply_and_temporary_roots_reclaim_after_release(job_db) -> None:
    with job_db.write() as conn:
        release_source = f"jobs/roots-ws/roots-job/.v/{'1697' * 8}/pending.json"
        keys = seed.seed_complete_root_set(conn, release_source_key=release_source)
        shared_source = f"roots-ws/hash/v2g0/m_{'c' * 32}/copying.txt"
        conn.execute(
            "update shared_resource_files set source_storage_key=%s where id='source-file'",
            (shared_source,),
        )
        keys["shared_resource_files.copying_source_storage_key"] = shared_source
        terminal_remote = seed.seed_request_staging(conn, state="done", execution_id="exec-done")
        terminal_local = seed.seed_lease_staging(conn, status="released", lease_id="lease-done")

    orphan_authority = f"jobs/roots-ws/roots-job/.v/{'1698' * 8}/orphan.json"
    orphan_material = f"roots-ws/hash/v2g0/m_{'d' * 32}/orphan.txt"
    orphan_package = "release-packages/roots-ws/3/orphan/raw"
    orphans = [orphan_authority, orphan_material, orphan_package, terminal_remote, terminal_local]
    entries = [_entry(key) for key in [*keys.values(), *orphans]]
    storage = _BatchStorage([entry.key for entry in entries])

    dry = _run(storage, entries, job_db, apply=False)
    assert storage.batches == []
    assert dry.error_count == 0

    applied = _run(storage, entries, job_db, apply=True)
    assert applied.error_count == 0
    assert set(storage.deleted) == set(orphans)
    assert set(keys.values()).isdisjoint(storage.deleted)
    assert set(storage.objects) == set(keys.values())

    with job_db.write() as conn:
        conn.execute("update workspace_packages set status='cancelled'")
        conn.execute(
            "update release_package_items set status='cancelled' where id='release-source'"
        )
        conn.execute("update shared_resource_versions set status='failed' where id='version'")
        conn.execute("update package_shares set status='failed' where id='share'")
        conn.execute(
            "update agent_execution_requests set state='done' where execution_id='exec-active'"
        )
        conn.execute("update executor_leases set status='released' where id='lease-active'")

    released = {
        keys["release_package_items.pending_source_storage_key"],
        keys["shared_resource_files.copying_source_storage_key"],
        keys["package_share_items.copying_source_storage_key"],
        keys["agent_execution_requests.active_staging"],
        keys["executor_leases.active_staging"],
    }
    second_entries = [_entry(key) for key in storage.objects]
    second = _run(storage, second_entries, job_db, apply=True)

    assert second.error_count == 0
    assert released.isdisjoint(storage.objects)
    assert set(storage.objects) == set(keys.values()) - released


def test_release_source_created_after_scan_is_saved_by_fresh_revalidate(job_db) -> None:
    protected = f"jobs/roots-ws/roots-job/.v/{'1699' * 8}/source.json"
    orphan = f"jobs/roots-ws/roots-job/.v/{'169a' * 8}/orphan.json"
    entries = [_entry(protected), _entry(orphan)]
    storage = _BatchStorage([protected, orphan])
    seeded = False

    def fresh(candidates: list[str]) -> set[str]:
        nonlocal seeded
        if not seeded:
            seeded = True
            with job_db.write() as conn:
                seed.seed_release_item(conn, source_key=protected)
        return job_db.existing_object_storage_keys(candidates)

    summary = run_gc(
        _lister(entries),
        job_db.scan_object_storage_keys,
        apply=True,
        client=storage,
        bucket="bucket",
        revalidate=fresh,
        revalidate_tx=lambda _conn, keys: fresh(keys),
        authority_guard=job_db.authority_delete_guard,
    )

    assert summary.stat("authority", "referenced", phase="apply").objects == 1
    assert protected in storage.objects
    assert orphan not in storage.objects


def test_active_staging_created_after_scan_is_saved_by_fresh_revalidate(job_db) -> None:
    protected = f"jobs-staging/{seed.WS}/{seed.JOB_ID}/exec-active/out.json"
    orphan = f"jobs-staging/{seed.WS}/{seed.JOB_ID}/exec-orphan/out.json"
    entries = [_entry(protected), _entry(orphan)]
    storage = _BatchStorage([protected, orphan])
    seeded = False

    def fresh(candidates: list[str]) -> set[str]:
        nonlocal seeded
        if not seeded:
            seeded = True
            with job_db.write() as conn:
                seed.seed_base(conn)
                seed.seed_request_staging(conn, state="claimed")
        return job_db.existing_object_storage_keys(candidates)

    summary = run_gc(
        _lister(entries),
        job_db.scan_object_storage_keys,
        apply=True,
        client=storage,
        bucket="bucket",
        revalidate=fresh,
        revalidate_tx=lambda _conn, keys: fresh(keys),
        authority_guard=job_db.authority_delete_guard,
    )

    assert summary.stat("staging", "referenced", phase="apply").objects == 1
    assert protected in storage.objects
    assert orphan not in storage.objects
