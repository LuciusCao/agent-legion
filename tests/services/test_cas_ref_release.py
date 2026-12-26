"""Incremental release of redundant dispatch-frozen CAS refs (#1695)."""

from __future__ import annotations

import gzip
import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from server.app.db.schema import init_db
from server.app.executors._lease_control import lock_job_mutation_and_read_generation
from server.app.executors.artifact_restore import restore_missing_inputs
from server.app.jobs import JobQueries
from server.app.jobs.queries.artifact_manifest_lock import lock_artifact_manifest_jobs
from server.app.services import job_artifact_maintenance
from server.app.services.artifact_orphan_gc import gc_orphans
from server.app.services.artifact_store import ArtifactStore
from server.app.services.job_artifact_maintenance import release_redundant_cas_refs
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from tests.fakes.artifact_rows import seed_artifact_row
from tests.fakes.storage import FakeObjectStorage
from tests.postgres_support import TEST_DATABASE_URL

_JOB_ID = "job-1"
_WORKSPACE_ID = "ws-1"
_NAME = "nested/input.bin"
_CONSUMER = "consumer"
_PRODUCER = "producer"
_PAYLOAD = b"authority-backed-input"


@pytest.fixture(autouse=True)
def _schema() -> None:
    init_db(TEST_DATABASE_URL)


@pytest.fixture
def job_db(tmp_path: Path) -> JobQueries:
    return JobQueries(TEST_DATABASE_URL, tmp_path / "jobs")


@pytest.fixture
def storage() -> FakeObjectStorage:
    return FakeObjectStorage()


@pytest.fixture
def object_store(job_db: JobQueries, storage: FakeObjectStorage) -> JobArtifactObjectStore:
    return JobArtifactObjectStore(job_db, storage)


def _seed_job(job_db: JobQueries, status: str = "completed", *, job_id: str = _JOB_ID) -> None:
    with job_db.write() as conn:
        conn.execute(
            "insert into workspaces(id, name) values (%s, 'ws') on conflict (id) do nothing",
            (_WORKSPACE_ID,),
        )
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id, title, status, storage_dir)"
            " values (%s, %s, 's', 's1', 't', %s, 'jobs/ws/job-1')",
            (job_id, _WORKSPACE_ID, status),
        )
        conn.execute(
            "insert into node_runs(job_id, node_key, status, finished_at)"
            " values (%s, %s, 'completed', now())",
            (job_id, _CONSUMER),
        )


def _seed_cas(
    job_db: JobQueries,
    tmp_path: Path,
    payload: bytes = _PAYLOAD,
    *,
    name: str = _NAME,
    job_id: str = _JOB_ID,
) -> tuple[ArtifactStore, str]:
    store = ArtifactStore(tmp_path / "cas", job_db)
    digest = store.put(payload)
    store.add_ref(job_id, _CONSUMER, name, digest)
    return store, digest


def _seed_authority(
    object_store: JobArtifactObjectStore,
    *,
    name: str = _NAME,
    node_key: str = _PRODUCER,
    payload: bytes = _PAYLOAD,
    stored: bytes | None = None,
    content_hash: str | None = None,
    version: str = "v1",
    job_id: str = _JOB_ID,
) -> dict[str, Any]:
    assert object_store.storage is not None
    key = f"jobs/{_WORKSPACE_ID}/{job_id}/.v/{version}/{name}"
    if stored is not None:
        key += ".gz"
    object_store.storage.objects[key] = payload if stored is None else stored
    return seed_artifact_row(
        object_store,
        workspace_id=_WORKSPACE_ID,
        job_id=job_id,
        node_key=node_key,
        name=name,
        storage_key=key,
        size_bytes=len(object_store.storage.objects[key]),
        content_hash=(
            hashlib.sha256(payload).hexdigest() if content_hash is None else content_hash
        ),
    )


def _release(job_db: JobQueries, object_store: JobArtifactObjectStore, **kwargs: Any) -> int:
    kwargs.setdefault("grace_seconds", 0)
    return release_redundant_cas_refs(object_store, job_db, **kwargs)


def _add_active_lease(job_db: JobQueries) -> None:
    with job_db.write() as conn:
        run_id = conn.execute("select id from node_runs where job_id=%s", (_JOB_ID,)).fetchone()[
            "id"
        ]
        conn.execute(
            "insert into executor_leases("
            " id, execution_id, executor_id, workspace_id, job_id, node_key, node_run_id,"
            " status, acquired_at, heartbeat_at, expires_at)"
            " values ('lease-1', 'exec-1', 'agent', %s, %s, %s, %s,"
            " 'active', now(), now(), now() + make_interval(hours => 1))",
            (_WORKSPACE_ID, _JOB_ID, _CONSUMER, run_id),
        )


def test_maintenance_run_once_schedules_ref_release(
    job_db: JobQueries,
    object_store: JobArtifactObjectStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[tuple[JobArtifactObjectStore, JobQueries]] = []
    monkeypatch.setattr(job_artifact_maintenance, "reupload_missing", lambda *args: 0)
    monkeypatch.setattr(job_artifact_maintenance, "evict_cache_to_capacity", lambda *args: 0)
    monkeypatch.setattr(
        job_artifact_maintenance,
        "release_redundant_cas_refs",
        lambda store, db: called.append((store, db)) or 1,
    )
    thread = job_artifact_maintenance.JobArtifactMaintenanceThread(
        object_store, job_db, SimpleNamespace(jobs_dir=tmp_path / "jobs")
    )

    thread.run_once()

    assert called == [(object_store, job_db)]


def test_releases_only_the_redundant_ref_and_is_idempotent(
    job_db: JobQueries,
    object_store: JobArtifactObjectStore,
    storage: FakeObjectStorage,
    tmp_path: Path,
) -> None:
    _seed_job(job_db)
    cas, digest = _seed_cas(job_db, tmp_path)
    row = _seed_authority(object_store)
    authority = dict(storage.objects)

    assert _release(job_db, object_store) == 1
    assert _release(job_db, object_store) == 0

    assert cas.refs_for_job(_JOB_ID) == []
    assert cas.open(digest).read_bytes() == _PAYLOAD
    assert object_store.row_for_node(_JOB_ID, _PRODUCER, _NAME) == row
    assert storage.objects == authority
    # Ref release does not bypass the existing physical-blob in-flight grace.
    assert gc_orphans(cas) == 0


def test_permanent_head_failures_advance_across_batches_restart_and_cycle(
    job_db: JobQueries,
    object_store: JobArtifactObjectStore,
    storage: FakeObjectStorage,
    tmp_path: Path,
) -> None:
    bad_keys: list[str] = []
    for index, job_id in enumerate(("job-bad-1", "job-bad-2")):
        _seed_job(job_db, job_id=job_id)
        _seed_cas(job_db, tmp_path, job_id=job_id)
        row = _seed_authority(object_store, job_id=job_id, version=f"bad-{index}")
        bad_keys.append(str(row["storage_key"]))
        del storage.objects[str(row["storage_key"])]
    _seed_job(job_db, job_id="job-good")
    good_cas, _ = _seed_cas(job_db, tmp_path, job_id="job-good")
    good_row = _seed_authority(object_store, job_id="job-good", version="good")
    with job_db.write() as conn:
        for hours, job_id in ((4, "job-bad-1"), (3, "job-bad-2"), (2, "job-good")):
            conn.execute(
                "update jobs set updated_at=now()-make_interval(hours => %s) where id=%s",
                (hours, job_id),
            )
    head_calls: list[str] = []
    real_head = storage.head_object

    def _record_head(key: str) -> Any:
        head_calls.append(key)
        return real_head(key)

    storage.head_object = _record_head  # type: ignore[method-assign]

    assert _release(job_db, object_store, limit=1) == 0
    assert _release(job_db, object_store, limit=1) == 0
    restarted_db = JobQueries(TEST_DATABASE_URL, job_db.jobs_dir)
    released = _release(restarted_db, object_store, limit=1)
    assert released == 1, (
        head_calls,
        restarted_db.get_global_settings_document("maintenance.cas_ref_release.cursor"),
        good_cas.refs_for_job("job-good"),
    )
    assert good_cas.refs_for_job("job-good") == []
    assert _release(restarted_db, object_store, limit=1) == 0
    assert _release(restarted_db, object_store, limit=1) == 0

    assert head_calls == [*bad_keys, str(good_row["storage_key"]), bad_keys[0]]


def test_cursor_advances_within_one_job_over_ineligible_rows(
    job_db: JobQueries,
    object_store: JobArtifactObjectStore,
    storage: FakeObjectStorage,
    tmp_path: Path,
) -> None:
    _seed_job(job_db)
    _seed_cas(job_db, tmp_path, name="bad.bin")
    bad = _seed_authority(object_store, name="bad.bin", version="bad")
    del storage.objects[str(bad["storage_key"])]
    cas, _ = _seed_cas(job_db, tmp_path, name="legacy.bin")
    _seed_cas(job_db, tmp_path, name="valid.bin")
    valid = _seed_authority(object_store, name="valid.bin", version="valid")
    head_calls: list[str] = []
    real_head = storage.head_object

    def _record_head(key: str) -> Any:
        head_calls.append(key)
        return real_head(key)

    storage.head_object = _record_head  # type: ignore[method-assign]

    assert _release(job_db, object_store, limit=1) == 0
    assert _release(job_db, object_store, limit=1) == 0
    assert _release(job_db, object_store, limit=1) == 1
    assert _release(job_db, object_store, limit=1) == 0
    assert _release(job_db, object_store, limit=1) == 0

    assert head_calls == [
        str(bad["storage_key"]),
        str(valid["storage_key"]),
        str(bad["storage_key"]),
    ]
    assert {ref["name"] for ref in cas.refs_for_job(_JOB_ID)} == {"bad.bin", "legacy.bin"}


@pytest.mark.parametrize("status", ["queued", "running", "failed", "cancelled"])
def test_non_completed_jobs_are_retained(
    job_db: JobQueries,
    object_store: JobArtifactObjectStore,
    tmp_path: Path,
    status: str,
) -> None:
    _seed_job(job_db, status)
    cas, _ = _seed_cas(job_db, tmp_path)
    _seed_authority(object_store)

    assert _release(job_db, object_store) == 0
    assert len(cas.refs_for_job(_JOB_ID)) == 1


def test_active_lease_and_active_request_are_retained(
    job_db: JobQueries, object_store: JobArtifactObjectStore, tmp_path: Path
) -> None:
    _seed_job(job_db)
    cas, _ = _seed_cas(job_db, tmp_path)
    _seed_authority(object_store)
    _add_active_lease(job_db)

    assert _release(job_db, object_store) == 0
    with job_db.write() as conn:
        conn.execute("update executor_leases set status='released' where job_id=%s", (_JOB_ID,))
        conn.execute(
            "insert into agent_execution_requests("
            " execution_id, workspace_id, job_id, node_key, agent_id, agent_definition_hash,"
            " node_concurrency_limit, state, queued_at, manifest_json)"
            " values ('exec-live', %s, %s, %s, 'agent', 'hash', 1,"
            " 'reporting', now(), '{}')",
            (_WORKSPACE_ID, _JOB_ID, _CONSUMER),
        )

    assert _release(job_db, object_store) == 0
    assert len(cas.refs_for_job(_JOB_ID)) == 1


def test_grace_and_historical_window_are_retained(
    job_db: JobQueries, object_store: JobArtifactObjectStore, tmp_path: Path
) -> None:
    _seed_job(job_db)
    cas, _ = _seed_cas(job_db, tmp_path)
    _seed_authority(object_store)

    assert _release(job_db, object_store, grace_seconds=600) == 0
    with job_db.write() as conn:
        conn.execute(
            "update jobs set updated_at=%s where id=%s",
            (datetime.now(UTC) - timedelta(days=2), _JOB_ID),
        )
    assert _release(job_db, object_store, grace_seconds=0, window_days=1) == 0
    assert len(cas.refs_for_job(_JOB_ID)) == 1


def test_legacy_hash_mismatch_other_hash_and_rmw_are_retained(
    job_db: JobQueries, object_store: JobArtifactObjectStore, tmp_path: Path
) -> None:
    _seed_job(job_db)
    cas, digest = _seed_cas(job_db, tmp_path)
    # No manifest: the legacy CAS ref is the only durable input identity.
    assert _release(job_db, object_store) == 0

    _seed_authority(object_store, content_hash="0" * 64)
    assert _release(job_db, object_store) == 0

    _seed_authority(object_store, node_key="matching", version="v2")
    _seed_authority(
        object_store,
        node_key="different",
        payload=b"different-authority-bytes",
        version="v3",
    )
    assert _release(job_db, object_store) == 0

    with job_db.write() as conn:
        conn.execute("delete from job_artifacts where node_key='different'")
    _seed_authority(object_store, node_key=_CONSUMER, version="rmw")
    assert _release(job_db, object_store) == 0
    assert [ref["hash"] for ref in cas.refs_for_job(_JOB_ID)] == [digest]


@pytest.mark.parametrize("head_case", ["missing", "wrong-size"])
def test_unproven_authority_head_is_retained(
    job_db: JobQueries,
    object_store: JobArtifactObjectStore,
    storage: FakeObjectStorage,
    tmp_path: Path,
    head_case: str,
) -> None:
    _seed_job(job_db)
    cas, _ = _seed_cas(job_db, tmp_path)
    row = _seed_authority(object_store)
    if head_case == "missing":
        del storage.objects[str(row["storage_key"])]
    else:
        storage.objects[str(row["storage_key"])] += b"changed-size"

    assert _release(job_db, object_store) == 0
    assert len(cas.refs_for_job(_JOB_ID)) == 1


def test_final_identity_recheck_rejects_manifest_retarget_after_head(
    job_db: JobQueries,
    object_store: JobArtifactObjectStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_job(job_db)
    cas, _ = _seed_cas(job_db, tmp_path)
    _seed_authority(object_store)

    def _retarget_then_pass_head(row: dict[str, Any]) -> bool:
        replacement = f"jobs/{_WORKSPACE_ID}/{_JOB_ID}/.v/replacement/{_NAME}"
        with job_db.write() as conn:
            conn.execute(
                "update job_artifacts set storage_key=%s where job_id=%s and node_key=%s and name=%s",
                (replacement, _JOB_ID, _PRODUCER, _NAME),
            )
        return True

    monkeypatch.setattr(object_store, "authority_head_matches", _retarget_then_pass_head)

    assert _release(job_db, object_store) == 0
    assert len(cas.refs_for_job(_JOB_ID)) == 1


def test_final_delete_waits_for_manifest_writer_commit(
    job_db: JobQueries,
    object_store: JobArtifactObjectStore,
    storage: FakeObjectStorage,
    tmp_path: Path,
) -> None:
    _seed_job(job_db)
    cas, _ = _seed_cas(job_db, tmp_path)
    _seed_authority(object_store)
    replacement = f"jobs/{_WORKSPACE_ID}/{_JOB_ID}/.v/committed-replacement/{_NAME}"
    head_started = threading.Event()
    real_head = storage.head_object

    def _signal_head(key: str) -> Any:
        result = real_head(key)
        head_started.set()
        return result

    storage.head_object = _signal_head  # type: ignore[method-assign]
    with ThreadPoolExecutor(max_workers=1) as pool:
        with job_db.write() as writer:
            lock_artifact_manifest_jobs(writer, [_JOB_ID])
            release = pool.submit(_release, job_db, object_store)
            assert head_started.wait(timeout=5)
            writer.execute(
                "update job_artifacts set storage_key=%s where job_id=%s and node_key=%s and name=%s",
                (replacement, _JOB_ID, _PRODUCER, _NAME),
            )
        # The writer commits only after HEAD; the release must wait on the same
        # manifest lock and then reject the replacement instead of using its old snapshot.
        assert release.result(timeout=5) == 0

    assert len(cas.refs_for_job(_JOB_ID)) == 1


def test_final_delete_waits_for_rerun_mutation_commit(
    job_db: JobQueries,
    object_store: JobArtifactObjectStore,
    storage: FakeObjectStorage,
    tmp_path: Path,
) -> None:
    _seed_job(job_db)
    cas, _ = _seed_cas(job_db, tmp_path)
    _seed_authority(object_store)
    head_started = threading.Event()
    real_head = storage.head_object

    def _signal_head(key: str) -> Any:
        result = real_head(key)
        head_started.set()
        return result

    storage.head_object = _signal_head  # type: ignore[method-assign]
    with ThreadPoolExecutor(max_workers=1) as pool:
        with job_db.write() as writer:
            assert lock_job_mutation_and_read_generation(writer, _JOB_ID) is not None
            release = pool.submit(_release, job_db, object_store)
            assert head_started.wait(timeout=5)
            writer.execute(
                "update jobs set status='queued', updated_at=now() where id=%s", (_JOB_ID,)
            )
        assert release.result(timeout=5) == 0

    assert len(cas.refs_for_job(_JOB_ID)) == 1


def test_final_ref_recheck_rejects_hash_rewrite_after_head(
    job_db: JobQueries,
    object_store: JobArtifactObjectStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_job(job_db)
    cas, _ = _seed_cas(job_db, tmp_path)
    _seed_authority(object_store)

    def _rewrite_ref_then_pass_head(row: dict[str, Any]) -> bool:
        replacement = cas.put(b"concurrent-new-input")
        with job_db.write() as conn:
            conn.execute(
                "update artifact_refs set hash=%s where job_id=%s and node_key=%s and name=%s",
                (replacement, _JOB_ID, _CONSUMER, _NAME),
            )
        return True

    monkeypatch.setattr(object_store, "authority_head_matches", _rewrite_ref_then_pass_head)

    assert _release(job_db, object_store) == 0
    assert [ref["hash"] for ref in cas.refs_for_job(_JOB_ID)] == [
        hashlib.sha256(b"concurrent-new-input").hexdigest()
    ]


def test_final_lease_recheck_rejects_rerun_after_head(
    job_db: JobQueries,
    object_store: JobArtifactObjectStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_job(job_db)
    cas, _ = _seed_cas(job_db, tmp_path)
    _seed_authority(object_store)

    def _start_rmw_then_pass_head(row: dict[str, Any]) -> bool:
        _add_active_lease(job_db)
        return True

    monkeypatch.setattr(object_store, "authority_head_matches", _start_rmw_then_pass_head)

    assert _release(job_db, object_store) == 0
    assert len(cas.refs_for_job(_JOB_ID)) == 1


def test_concurrent_rmw_between_head_and_delete_is_retained(
    job_db: JobQueries,
    object_store: JobArtifactObjectStore,
    storage: FakeObjectStorage,
    tmp_path: Path,
) -> None:
    _seed_job(job_db)
    cas, _ = _seed_cas(job_db, tmp_path)
    _seed_authority(object_store)
    head_started = threading.Event()
    finish_head = threading.Event()
    real_head = storage.head_object

    def _paused_head(key: str) -> Any:
        result = real_head(key)
        head_started.set()
        assert finish_head.wait(timeout=5)
        return result

    storage.head_object = _paused_head  # type: ignore[method-assign]
    with ThreadPoolExecutor(max_workers=1) as pool:
        release = pool.submit(_release, job_db, object_store)
        assert head_started.wait(timeout=5)
        _seed_authority(object_store, node_key=_CONSUMER, version="rmw")
        with job_db.write() as conn:
            conn.execute(
                "update job_artifacts set uploaded_at=now()-make_interval(hours => 1)"
                " where job_id=%s and node_key=%s",
                (_JOB_ID, _CONSUMER),
            )
        finish_head.set()
        assert release.result(timeout=5) == 0

    assert len(cas.refs_for_job(_JOB_ID)) == 1


def test_duplicate_concurrent_release_has_one_winner(
    job_db: JobQueries,
    object_store: JobArtifactObjectStore,
    storage: FakeObjectStorage,
    tmp_path: Path,
) -> None:
    _seed_job(job_db)
    cas, _ = _seed_cas(job_db, tmp_path)
    _seed_authority(object_store)
    both_heads = threading.Barrier(2)
    real_head = storage.head_object

    def _barrier_head(key: str) -> Any:
        result = real_head(key)
        both_heads.wait(timeout=5)
        return result

    storage.head_object = _barrier_head  # type: ignore[method-assign]
    other_db = JobQueries(TEST_DATABASE_URL, job_db.jobs_dir)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [
            future.result(timeout=10)
            for future in (
                pool.submit(_release, job_db, object_store),
                pool.submit(_release, other_db, object_store),
            )
        ]

    assert sorted(results) == [0, 1]
    assert cas.refs_for_job(_JOB_ID) == []


def test_gzip_nested_ref_release_preserves_authority_hydration(
    job_db: JobQueries,
    object_store: JobArtifactObjectStore,
    tmp_path: Path,
) -> None:
    _seed_job(job_db)
    cas, _ = _seed_cas(job_db, tmp_path)
    row = _seed_authority(object_store, stored=gzip.compress(_PAYLOAD))

    assert _release(job_db, object_store) == 1
    assert cas.refs_for_job(_JOB_ID) == []
    assert object_store.row_for_node(_JOB_ID, _PRODUCER, _NAME) == row

    restored_dir = tmp_path / "restored"
    restored_dir.mkdir()
    restore_missing_inputs(object_store, job_id=_JOB_ID, job_dir=restored_dir, inputs=(_NAME,))
    assert (restored_dir / _NAME).read_bytes() == _PAYLOAD
