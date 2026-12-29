from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from server.app.executors.models import MemoHitTargetUnavailable
from server.app.jobs import JobQueries
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from tests.executors.node_memo_hit_helpers import completed_case, hit_request, lookup, target_case
from tests.fakes.storage import FakeObjectStorage


class _BlockingTargetHeadStorage(FakeObjectStorage):
    def __init__(self) -> None:
        super().__init__()
        self.armed = False
        self.started = threading.Event()
        self.release = threading.Event()

    def head_object(self, storage_key: str):
        if self.armed:
            self.started.set()
            assert self.release.wait(timeout=10)
        return super().head_object(storage_key)


def test_gc_delete_before_publication_fails_target_revalidation_without_row(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    hit = lookup(source, target, storage).hit
    assert hit is not None
    store = JobArtifactObjectStore(job_db, storage)

    assert store.delete_objects_guarded(
        [{"storage_key": key} for key in hit.target_keys], target.job_id
    ) == set(hit.target_keys)
    with pytest.raises(MemoHitTargetUnavailable):
        target.repo.complete_memo_hit(hit_request(target, hit), hit.rows, storage)

    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s", (target.job_id,)
            ).fetchone()["n"]
            == 0
        )
        assert (
            conn.execute(
                "select status from job_nodes where job_id=%s", (target.job_id,)
            ).fetchone()["status"]
            == "pending"
        )


def test_writer_lock_defers_concurrent_gc_and_manifest_root_protects_on_commit(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = _BlockingTargetHeadStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    hit = lookup(source, target, storage).hit
    assert hit is not None
    store = JobArtifactObjectStore(job_db, storage)
    storage.armed = True

    with ThreadPoolExecutor(max_workers=1) as pool:
        completing = pool.submit(
            target.repo.complete_memo_hit, hit_request(target, hit), hit.rows, storage
        )
        assert storage.started.wait(timeout=10)
        deleted = store.delete_objects_guarded(
            [{"storage_key": key} for key in hit.target_keys], target.job_id
        )
        assert deleted == set()
        storage.release.set()
        assert completing.result(timeout=20) is True

    assert set(hit.target_keys).issubset(storage.objects)
    with job_db.read() as conn:
        rows = conn.execute(
            "select storage_key from job_artifacts where job_id=%s", (target.job_id,)
        ).fetchall()
    assert {row["storage_key"] for row in rows} == set(hit.target_keys)
    assert (
        store.delete_objects_guarded(
            [{"storage_key": key} for key in hit.target_keys], target.job_id
        )
        == set()
    )
    assert set(hit.target_keys).issubset(storage.objects)
