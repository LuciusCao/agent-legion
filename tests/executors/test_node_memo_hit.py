from __future__ import annotations

import json
from pathlib import Path

import pytest

from server.app.executors import _artifact_promotion, _lease_memo_hit
from server.app.executors.artifact_restore import restore_missing_inputs
from server.app.jobs import JobQueries
from server.app.jobs.atomic_mutations import mark_nodes_for_rerun
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.node_memo_copy import discard_memo_copied_objects
from tests.executors.node_memo_hit_helpers import (
    completed_case,
    hit_request,
    lookup,
    target_case,
)
from tests.executors.node_memo_store_helpers import _entries
from tests.fakes.storage import FakeObjectStorage


@pytest.mark.parametrize("compressed", [False, True])
def test_hit_copies_to_fresh_target_and_records_provenance_without_cache_write(
    job_db: JobQueries, tmp_path: Path, compressed: bool
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage, compressed=compressed)
    target = target_case(source, job_db, tmp_path)
    source_entry = _entries(source)[0]

    decision = lookup(source, target, storage)

    assert decision.kind == "hit"
    hit = decision.hit
    assert hit is not None
    assert target.repo.complete_memo_hit(hit_request(target, hit), hit.rows, storage) is True
    assert len(_entries(source)) == 1
    with job_db.read() as conn:
        rows = conn.execute(
            "select name, storage_key, size_bytes, content_hash from job_artifacts"
            " where job_id=%s order by name",
            (target.job_id,),
        ).fetchall()
        target_node = conn.execute(
            "select status from job_nodes where job_id=%s", (target.job_id,)
        ).fetchone()
        run = conn.execute(
            "select status, runner, config_snapshot_json from node_runs"
            " where job_id=%s order by id desc limit 1",
            (target.job_id,),
        ).fetchone()
        refs = conn.execute("select count(*) as n from node_memo_object_refs").fetchone()
        active_leases = conn.execute(
            "select count(*) as n from executor_leases where status='active'"
        ).fetchone()
    assert len(rows) == 1
    assert rows[0]["storage_key"] not in {obj["storage_key"] for obj in hit.entry["objects"]}
    assert rows[0]["storage_key"].startswith(f"jobs/{target.workspace_id}/{target.job_id}/.v/")
    assert storage.objects[rows[0]["storage_key"]].startswith(b"\x1f\x8b") is compressed
    assert target_node["status"] == "completed"
    assert run["status"] == "completed" and run["runner"] == "memo_hit"
    snapshot = json.loads(run["config_snapshot_json"])
    reuse = snapshot["_node_memo"]["reuse"]
    assert reuse["source_job_id"] == source.job_id
    assert reuse["source_node_run_id"] == source_entry["source_node_run_id"]
    assert reuse["fingerprint_hash"] == hit.fingerprint.fingerprint_hash
    assert reuse["node_execution_started"] is False
    assert int(refs["n"]) == 1 and int(active_leases["n"]) == 0
    hydrated = tmp_path / "hydrated" / target.job_id
    hydrated.mkdir(parents=True)
    restore_missing_inputs(
        JobArtifactObjectStore(job_db, storage),
        job_id=target.job_id,
        job_dir=hydrated,
        inputs=(target.node.outputs[0],),
    )
    assert (hydrated / target.node.outputs[0]).read_bytes() == b'{"output":"out.json"}\n'


def test_source_job_deletion_preserves_memo_root_and_hit_remains_reusable(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    source_objects = (
        _entries(source)[0]["source_job_id"],
        [
            dict(obj)
            for obj in job_db.get_node_memo_entry(source.workspace_id, _entries(source)[0]["id"])[
                "objects"
            ]
        ],
    )
    store = JobArtifactObjectStore(job_db, storage)

    store.delete_objects(source_objects[1])
    assert set(storage.objects) == {obj["storage_key"] for obj in source_objects[1]}
    with job_db.write() as conn:
        conn.execute("delete from jobs where id=%s", (source_objects[0],))

    decision = lookup(source, target, storage)

    assert decision.kind == "hit"
    hit = decision.hit
    assert hit is not None
    assert target.repo.complete_memo_hit(hit_request(target, hit), hit.rows, storage) is True
    assert set(storage.objects) >= {obj["storage_key"] for obj in source_objects[1]}


def test_reset_after_copy_rejects_stale_completion_and_retry_uses_new_fresh_keys(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    first = lookup(source, target, storage)
    assert first.hit is not None
    with job_db.write() as conn:
        mark_nodes_for_rerun(conn, target.job_id, [target.node.key], {target.node.key: []})

    assert (
        target.repo.complete_memo_hit(hit_request(target, first.hit), first.hit.rows, storage)
        is False
    )
    discard_memo_copied_objects(storage, first.hit.target_keys)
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
    assert not set(first.hit.target_keys).intersection(storage.objects)

    second = lookup(source, target, storage)
    assert second.hit is not None
    assert not set(second.hit.target_keys).intersection(first.hit.target_keys)
    assert (
        target.repo.complete_memo_hit(
            hit_request(target, second.hit, generation=1), second.hit.rows, storage
        )
        is True
    )


def test_finish_failure_rolls_back_claim_manifest_and_completion(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    decision = lookup(source, target, storage)
    hit = decision.hit
    assert hit is not None
    original = _lease_memo_hit.finish_lease

    def fail_after_finish(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("injected post-finish DB failure")

    monkeypatch.setattr(_lease_memo_hit, "finish_lease", fail_after_finish)
    with pytest.raises(RuntimeError, match="post-finish"):
        target.repo.complete_memo_hit(hit_request(target, hit), hit.rows, storage)
    discard_memo_copied_objects(storage, hit.target_keys)

    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s", (target.job_id,)
            ).fetchone()["n"]
            == 0
        )
        assert (
            conn.execute(
                "select count(*) as n from executor_leases where job_id=%s", (target.job_id,)
            ).fetchone()["n"]
            == 0
        )
        assert (
            conn.execute(
                "select status from job_nodes where job_id=%s", (target.job_id,)
            ).fetchone()["status"]
            == "pending"
        )
        assert (
            conn.execute(
                "select count(*) as n from node_runs where job_id=%s and status='completed'",
                (target.job_id,),
            ).fetchone()["n"]
            == 0
        )
    assert len(_entries(source)) == 1


def test_second_row_registration_failure_rolls_back_entire_hit(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = FakeObjectStorage()
    outputs = ("a.json", "b.json")
    source = completed_case(job_db, tmp_path, storage, outputs=outputs)
    target = target_case(source, job_db, tmp_path, outputs=outputs)
    hit = lookup(source, target, storage).hit
    assert hit is not None
    original = _artifact_promotion.upsert_artifact_row_tx
    calls = 0

    def fail_second_row(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("injected second-row registration failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(_artifact_promotion, "upsert_artifact_row_tx", fail_second_row)
    with pytest.raises(RuntimeError, match="second-row"):
        target.repo.complete_memo_hit(hit_request(target, hit), hit.rows, storage)
    discard_memo_copied_objects(storage, hit.target_keys)

    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s", (target.job_id,)
            ).fetchone()["n"]
            == 0
        )
        assert (
            conn.execute(
                "select count(*) as n from executor_leases where job_id=%s", (target.job_id,)
            ).fetchone()["n"]
            == 0
        )
        assert (
            conn.execute(
                "select status from job_nodes where job_id=%s", (target.job_id,)
            ).fetchone()["status"]
            == "pending"
        )
        assert conn.execute("select count(*) as n from node_memo_entries").fetchone()["n"] == 1
        assert conn.execute("select count(*) as n from node_memo_object_refs").fetchone()["n"] == 2


@pytest.mark.parametrize("mode", ["supersede", "delete_history"])
def test_source_supersede_or_run_history_deletion_keeps_refs_reusable(
    job_db: JobQueries, tmp_path: Path, mode: str
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    with job_db.write() as conn:
        if mode == "supersede":
            mark_nodes_for_rerun(
                conn,
                source.job_id,
                [source.node.key],
                {source.node.key: []},
                staged_artifact_names=frozenset(source.node.outputs),
                memo_force_recompute=False,
            )
        else:
            conn.execute("delete from executor_leases where job_id=%s", (source.job_id,))
            conn.execute("delete from node_runs where job_id=%s", (source.job_id,))
            conn.execute("delete from job_artifacts where job_id=%s", (source.job_id,))
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s", (source.job_id,)
            ).fetchone()["n"]
            == 0
        )

    decision = lookup(source, target, storage)

    assert decision.kind == "hit"
    hit = decision.hit
    assert hit is not None
    assert target.repo.complete_memo_hit(hit_request(target, hit), hit.rows, storage) is True
    assert len(_entries(source)) == 1


def test_entry_close_after_committed_hit_does_not_change_target_authority(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    hit = lookup(source, target, storage).hit
    assert hit is not None
    assert target.repo.complete_memo_hit(hit_request(target, hit), hit.rows, storage) is True
    target_keys = set(hit.target_keys)

    assert job_db.invalidate_node_memo_entry(source.workspace_id, str(hit.entry["id"]))

    assert target_keys.issubset(storage.objects)
    with job_db.read() as conn:
        rows = conn.execute(
            "select storage_key from job_artifacts where job_id=%s", (target.job_id,)
        ).fetchall()
        entry = conn.execute(
            "select status from node_memo_entries where id=%s", (hit.entry["id"],)
        ).fetchone()
        refs = conn.execute(
            "select count(*) as n from node_memo_object_refs where released_at is null"
        ).fetchone()
    assert {row["storage_key"] for row in rows} == target_keys
    assert entry["status"] == "invalidated" and int(refs["n"]) == 0
