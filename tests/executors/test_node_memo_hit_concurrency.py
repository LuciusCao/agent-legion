from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from server.app.executors.leases import ExecutorLeaseRepository
from server.app.jobs import JobQueries
from server.app.services.node_memo_copy import discard_memo_copied_objects
from tests.executors.node_memo_hit_helpers import completed_case, hit_request, lookup, target_case
from tests.executors.node_memo_store_helpers import _entries
from tests.fakes.storage import FakeObjectStorage


def _synchronized_claims(monkeypatch: pytest.MonkeyPatch, parties: int) -> threading.Barrier:
    barrier = threading.Barrier(parties)
    original = ExecutorLeaseRepository.complete_memo_hit

    def synchronized(self, request, rows, storage):
        barrier.wait(timeout=15)
        return original(self, request, rows, storage)

    monkeypatch.setattr(ExecutorLeaseRepository, "complete_memo_hit", synchronized)
    return barrier


def test_same_fingerprint_jobs_publish_independent_targets_with_one_source_entry(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    first = target_case(source, job_db, tmp_path)
    second = target_case(source, job_db, tmp_path)
    first_hit = lookup(source, first, storage).hit
    second_hit = lookup(source, second, storage).hit
    assert first_hit is not None and second_hit is not None
    barrier = _synchronized_claims(monkeypatch, 3)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_result = pool.submit(
            first.repo.complete_memo_hit, hit_request(first, first_hit), first_hit.rows, storage
        )
        second_result = pool.submit(
            second.repo.complete_memo_hit,
            hit_request(second, second_hit),
            second_hit.rows,
            storage,
        )
        barrier.wait(timeout=15)
        outcomes = [first_result.result(timeout=30), second_result.result(timeout=30)]

    assert outcomes == [True, True]
    assert first_hit.target_keys != second_hit.target_keys
    assert len(_entries(source)) == 1
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id in (%s, %s)",
                (first.job_id, second.job_id),
            ).fetchone()["n"]
            == 2
        )
        assert (
            conn.execute(
                "select count(*) as n from node_runs where job_id in (%s, %s)"
                " and status='completed'",
                (first.job_id, second.job_id),
            ).fetchone()["n"]
            == 2
        )


def test_duplicate_same_target_has_one_winner_and_no_extra_run_or_active_lease(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    first_hit = lookup(source, target, storage).hit
    second_hit = lookup(source, target, storage).hit
    assert first_hit is not None and second_hit is not None
    barrier = _synchronized_claims(monkeypatch, 3)
    hits = [first_hit, second_hit]

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(target.repo.complete_memo_hit, hit_request(target, hit), hit.rows, storage)
            for hit in hits
        ]
        barrier.wait(timeout=15)
        outcomes = [future.result(timeout=30) for future in futures]

    assert sorted(outcomes) == [False, True]
    loser = hits[outcomes.index(False)]
    discard_memo_copied_objects(storage, loser.target_keys)
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from node_runs where job_id=%s and status='completed'",
                (target.job_id,),
            ).fetchone()["n"]
            == 1
        )
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s", (target.job_id,)
            ).fetchone()["n"]
            == 1
        )
        assert (
            conn.execute(
                "select count(*) as n from executor_leases where status='active'"
            ).fetchone()["n"]
            == 0
        )
    assert len(_entries(source)) == 1
