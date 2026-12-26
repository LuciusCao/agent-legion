from __future__ import annotations

import threading
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from server.app.db.pools import pool_for
from server.app.jobs import JobQueries
from server.app.jobs.queries import sweep_guard
from server.app.services import job_artifact_objects
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.s3_gc_runner import run_gc
from server.app.services.s3_jobs_gc import ObjectEntry
from tests.db.object_reference_roots import roots_testlib as seed
from tests.fakes.storage import FakeObjectStorage
from tests.helpers.pg_waits import backend_pid, wait_until_waiter_blocked_by


class _RaceStorage(FakeObjectStorage):
    def __init__(self, keys: list[str] = (), *, block_put=False, block_delete=False) -> None:
        super().__init__(objects={key: b"old" for key in keys})
        self.block_put = block_put
        self.block_delete = block_delete
        self.put_entered = threading.Event()
        self.delete_entered = threading.Event()
        self.allow_put = threading.Event()
        self.allow_delete = threading.Event()
        self.last_key = ""
        self.sequence: list[str] = []
        self.batches: list[list[str]] = []

    def put_stream(self, storage_key, stream, size_bytes, content_type="") -> None:
        super().put_stream(storage_key, stream, size_bytes, content_type)
        self.last_key = storage_key
        self.sequence.append("put")
        self.put_entered.set()
        if self.block_put:
            assert self.allow_put.wait(timeout=15)

    def delete_objects(self, Bucket: str, Delete: dict) -> dict:
        self.delete_entered.set()
        if self.block_delete:
            assert self.allow_delete.wait(timeout=15)
        keys = [item["Key"] for item in Delete["Objects"]]
        self.batches.append(keys)
        for item in Delete["Objects"]:
            self.delete_object(item["Key"])
            self.sequence.append("delete")
        return {"Errors": []}


def _entry(key: str) -> ObjectEntry:
    return ObjectEntry(key, datetime.now(UTC) - timedelta(hours=72), 1)


def _pool_one_db(job_db, tmp_path, monkeypatch) -> JobQueries:
    monkeypatch.setenv("AGENT_LEGION_DB_POOL_MAX_SIZE", "1")
    dsn = f"{job_db.dsn_identity}&application_name=gc-pool1-{uuid.uuid4().hex[:12]}"
    pool_db = JobQueries(dsn, tmp_path / "pool1-jobs")
    pool_for(dsn).timeout = 0.05
    return pool_db


def _apply(job_db, storage: _RaceStorage, key: str):
    def lister(prefix: str):
        if key.startswith(prefix):
            yield _entry(key)

    return run_gc(
        lister,
        job_db.scan_object_storage_keys,
        apply=True,
        client=storage,
        bucket="bucket",
        revalidate=job_db.existing_object_storage_keys,
        revalidate_tx=job_db.existing_object_storage_keys_tx,
        authority_guard=job_db.authority_delete_guard,
    )


def _upload(store: JobArtifactObjectStore, path, errors: list[Exception]) -> None:
    try:
        store.upload(
            workspace_id=seed.WS,
            job_id=seed.JOB_ID,
            node_key="node",
            name="out.json",
            local_path=path,
        )
    except Exception as exc:
        errors.append(exc)


def test_direct_writer_holding_authority_lock_defers_gc_before_registration(
    job_db, tmp_path, monkeypatch
) -> None:
    with job_db.write() as conn:
        seed.seed_base(conn)
    gc_db = _pool_one_db(job_db, tmp_path, monkeypatch)
    path = tmp_path / "out.json"
    path.write_bytes(b"new")
    storage = _RaceStorage(block_put=True)
    store = JobArtifactObjectStore(job_db, storage)
    writer_errors: list[Exception] = []
    writer = threading.Thread(target=_upload, args=(store, path, writer_errors))
    writer.start()
    assert storage.put_entered.wait(timeout=15)
    key = storage.last_key

    try:
        summary = _apply(gc_db, storage, key)

        assert summary.stat("authority", "guard_deferred", phase="apply").objects == 1
        assert storage.objects[key] == b"new"
        assert storage.deleted == []
    finally:
        storage.allow_put.set()
    writer.join(timeout=15)
    assert not writer.is_alive()
    assert writer_errors == []
    assert store.lookup(seed.JOB_ID, "out.json")["storage_key"] == key
    assert storage.objects[key] == b"new"


def test_gc_holding_authority_lock_blocks_direct_put_until_delete_finishes(
    job_db, tmp_path, monkeypatch
) -> None:
    with job_db.write() as conn:
        seed.seed_base(conn)
    gc_db = _pool_one_db(job_db, tmp_path, monkeypatch)
    attempt = "1696" * 8
    key = f"jobs/{seed.WS}/{seed.JOB_ID}/.v/{attempt}/out.json"
    monkeypatch.setattr(job_artifact_objects, "uuid4", lambda: SimpleNamespace(hex=attempt))
    storage = _RaceStorage([key], block_delete=True)
    store = JobArtifactObjectStore(job_db, storage)
    gc_pids: list[int] = []
    original_write = sweep_guard.write_transaction

    @contextmanager
    def capture_guard_pid(path):
        with original_write(path) as conn:
            gc_pids.append(backend_pid(conn))
            yield conn

    monkeypatch.setattr(sweep_guard, "write_transaction", capture_guard_pid)
    writer_pids: list[int] = []
    writer_lock_entered = threading.Event()
    original_lock = job_artifact_objects._lock_authority_keys_tx

    def capture_writer_pid(conn, keys):
        writer_pids.append(backend_pid(conn))
        writer_lock_entered.set()
        return original_lock(conn, keys)

    monkeypatch.setattr(job_artifact_objects, "_lock_authority_keys_tx", capture_writer_pid)
    summaries = []
    gc_errors: list[Exception] = []

    def apply() -> None:
        try:
            summaries.append(_apply(gc_db, storage, key))
        except Exception as exc:
            gc_errors.append(exc)

    gc_thread = threading.Thread(target=apply)
    gc_thread.start()
    assert storage.delete_entered.wait(timeout=15)
    assert gc_pids
    path = tmp_path / "out.json"
    path.write_bytes(b"new")
    writer_errors: list[Exception] = []
    writer = threading.Thread(target=_upload, args=(store, path, writer_errors))
    writer.start()
    assert writer_lock_entered.wait(timeout=15)
    assert writer_pids
    wait_until_waiter_blocked_by(writer_pids[0], gc_pids[0], thread=writer)

    storage.allow_delete.set()
    gc_thread.join(timeout=15)
    writer.join(timeout=15)

    assert not gc_thread.is_alive()
    assert not writer.is_alive()
    assert gc_errors == []
    assert writer_errors == []
    assert storage.sequence == ["delete", "put"]
    assert summaries[0].stat("authority", "deleted", phase="apply").objects == 1
    assert store.lookup(seed.JOB_ID, "out.json")["storage_key"] == key
    assert storage.objects[key] == b"new"


def test_pool_one_apply_reuses_guard_connection_across_batches(
    job_db, tmp_path, monkeypatch, caplog
) -> None:
    pool_db = _pool_one_db(job_db, tmp_path, monkeypatch)
    with job_db.write() as conn:
        seed.seed_base(conn)
    keys = [
        f"jobs/{seed.WS}/{seed.JOB_ID}/.v/{suffix * 8}/out.json"
        for suffix in ("1701", "1702", "1703")
    ]
    storage = _RaceStorage(keys)

    def lister(prefix: str):
        for key in keys:
            if key.startswith(prefix):
                yield _entry(key)

    def forbidden_pooled_revalidate(_keys: list[str]) -> set[str]:
        raise AssertionError("authority fresh roots must reuse the guard connection")

    with caplog.at_level("WARNING"):
        summary = run_gc(
            lister,
            pool_db.scan_object_storage_keys,
            apply=True,
            client=storage,
            bucket="bucket",
            revalidate=forbidden_pooled_revalidate,
            revalidate_tx=pool_db.existing_object_storage_keys_tx,
            authority_guard=pool_db.authority_delete_guard,
            page_size=1,
            delete_batch_size=1,
        )

    assert summary.error_count == 0
    assert summary.stat("authority", "revalidate_error", phase="apply").objects == 0
    assert summary.stat("authority", "deleted", phase="apply").objects == len(keys)
    assert storage.deleted == keys
    assert len(storage.batches) == len(keys)
    assert "PoolTimeout" not in caplog.text


def test_pool_one_revalidate_failure_still_withholds_delete(
    job_db, tmp_path, monkeypatch, caplog
) -> None:
    pool_db = _pool_one_db(job_db, tmp_path, monkeypatch)
    with job_db.write() as conn:
        seed.seed_base(conn)
    key = f"jobs/{seed.WS}/{seed.JOB_ID}/.v/{'1704' * 8}/out.json"
    storage = _RaceStorage([key])

    def lister(prefix: str):
        if key.startswith(prefix):
            yield _entry(key)

    def fail_fresh(_conn, _keys: list[str]) -> set[str]:
        raise RuntimeError("injected fresh roots failure")

    with caplog.at_level("WARNING"):
        summary = run_gc(
            lister,
            pool_db.scan_object_storage_keys,
            apply=True,
            client=storage,
            bucket="bucket",
            revalidate=pool_db.existing_object_storage_keys,
            revalidate_tx=fail_fresh,
            authority_guard=pool_db.authority_delete_guard,
        )

    assert summary.stat("authority", "revalidate_error", phase="apply").objects == 1
    assert summary.stat("authority", "deleted", phase="apply").objects == 0
    assert summary.error_count == 1
    assert storage.deleted == []
    assert storage.batches == []
    assert "injected fresh roots failure" not in caplog.text
    assert "PoolTimeout" not in caplog.text
