from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from server.app.executors.leases import ExecutorLeaseRepository
from server.app.jobs import JobQueries
from server.app.jobs.atomic_mutations import mark_nodes_for_rerun
from server.app.services.node_memo_copy import discard_memo_copied_objects
from server.app.services.node_memo_publication import reconcile_memo_publication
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
    job_dir = target.repo.data_dir / "jobs" / target.job_id
    assert (job_dir / "out.json").read_bytes() == b'{"output":"out.json"}\n'
    assert list(job_dir.glob(".memo-hit-*")) == []


def test_delayed_commit_after_unknown_probe_cannot_be_stranded_by_cleanup(
    job_db: JobQueries, tmp_path: Path
) -> None:
    """A lost client response can leave the original transaction in flight."""
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    hit = lookup(source, target, storage).hit
    assert hit is not None
    request = hit_request(target, hit)
    allow_commit = threading.Event()
    original = target.repo.complete_memo_hit

    def delayed_publication() -> bool:
        assert allow_commit.wait(timeout=15)
        return original(request, hit.rows, storage)

    with ThreadPoolExecutor(max_workers=1) as pool:
        publication = pool.submit(delayed_publication)
        try:
            outcome = reconcile_memo_publication(
                job_db,
                hit,
                target_job_id=target.job_id,
                hit_metadata={},
            )
            if outcome.cleanup_allowed:
                allow_commit.set()
                assert publication.result(timeout=30) is True
                discard_memo_copied_objects(storage, hit.target_keys)
        finally:
            allow_commit.set()
            assert publication.result(timeout=30) is True

    with job_db.read() as conn:
        rows = conn.execute(
            "select storage_key from job_artifacts where job_id=%s", (target.job_id,)
        ).fetchall()
        node = conn.execute(
            "select status from job_nodes where job_id=%s", (target.job_id,)
        ).fetchone()
    assert node["status"] == "completed"
    assert {row["storage_key"] for row in rows} == set(hit.target_keys)
    assert set(hit.target_keys).issubset(storage.objects)
    assert outcome.kind == "publication_unknown"
    assert outcome.cleanup_allowed is False


@pytest.mark.parametrize(
    ("claim_rejected", "expected_kind", "cleanup_allowed"),
    [(False, "publication_unknown", False), (True, "superseded", True)],
)
def test_reset_reconciliation_compensates_only_explicit_rejection(
    job_db: JobQueries,
    tmp_path: Path,
    claim_rejected: bool,
    expected_kind: str,
    cleanup_allowed: bool,
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    hit = lookup(source, target, storage).hit
    assert hit is not None
    with job_db.write() as conn:
        mark_nodes_for_rerun(conn, target.job_id, [target.node.key], {target.node.key: []})

    outcome = reconcile_memo_publication(
        job_db,
        hit,
        target_job_id=target.job_id,
        hit_metadata={},
        claim_rejected=claim_rejected,
    )
    if outcome.cleanup_allowed:
        discard_memo_copied_objects(storage, hit.target_keys)
        assert set(hit.target_keys).isdisjoint(storage.objects)
    else:
        assert set(hit.target_keys).issubset(storage.objects)

    assert outcome.kind == expected_kind
    assert outcome.cleanup_allowed is cleanup_allowed


def test_explicit_rejection_cleanup_failure_retries_with_fresh_keys(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    first = lookup(source, target, storage).hit
    assert first is not None
    with job_db.write() as conn:
        mark_nodes_for_rerun(conn, target.job_id, [target.node.key], {target.node.key: []})
    assert target.repo.complete_memo_hit(hit_request(target, first), first.rows, storage) is False
    outcome = reconcile_memo_publication(
        job_db,
        first,
        target_job_id=target.job_id,
        hit_metadata={},
        claim_rejected=True,
    )
    storage.fail_deletes = True

    if outcome.cleanup_allowed:
        discard_memo_copied_objects(storage, first.target_keys)

    assert outcome.kind == "superseded"
    assert set(first.target_keys).issubset(storage.objects)
    storage.fail_deletes = False
    second = lookup(source, target, storage).hit
    assert second is not None
    assert set(second.target_keys).isdisjoint(first.target_keys)
    assert (
        target.repo.complete_memo_hit(
            hit_request(target, second, generation=1), second.rows, storage
        )
        is True
    )
    assert set(first.target_keys).issubset(storage.objects)
    assert set(second.target_keys).issubset(storage.objects)
    with job_db.read() as conn:
        rows = conn.execute(
            "select storage_key from job_artifacts where job_id=%s", (target.job_id,)
        ).fetchall()
    assert {row["storage_key"] for row in rows} == set(second.target_keys)
