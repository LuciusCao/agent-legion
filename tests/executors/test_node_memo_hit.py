from __future__ import annotations

import json
from pathlib import Path

import pytest

from server.app.executors import _artifact_promotion, _file_promotion, _lease_memo_hit
from server.app.executors.artifact_restore import restore_missing_inputs
from server.app.executors.models import MemoHitTargetUnavailable
from server.app.jobs import JobQueries
from server.app.jobs.atomic_mutations import mark_nodes_for_rerun
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.node_memo_copy import discard_memo_copied_objects
from server.app.services.node_memo_fingerprint import declared_names_in_order
from server.app.workflows.definition import workflow_definition_from_mapping
from server.app.workflows.workflow_branching import evaluate_branches
from tests.executors.node_memo_hit_helpers import (
    completed_case,
    hit_request,
    lookup,
    seed_stale_output,
    target_case,
)
from tests.executors.node_memo_store_helpers import _entries
from tests.fakes.storage import FakeObjectStorage


class _FailReadStorage(FakeObjectStorage):
    def __init__(self) -> None:
        super().__init__()
        self.fail_read = ""

    def open_stream(self, storage_key: str, *, if_match: str = ""):
        if storage_key == self.fail_read:
            raise ConnectionError("injected local staging GET failure")
        return super().open_stream(storage_key, if_match=if_match)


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


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("local_state", ["missing", "same", "stale"])
def test_hit_promotes_verified_bytes_for_every_local_cache_state(
    job_db: JobQueries, tmp_path: Path, compressed: bool, local_state: str
) -> None:
    outputs = ("nested/out.json", "other.json")
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage, outputs=outputs, compressed=compressed)
    target = target_case(source, job_db, tmp_path, outputs=outputs)
    for name in outputs:
        if local_state == "missing":
            continue
        expected = f'{{"output":"{name}"}}\n'.encode()
        seed_stale_output(
            target,
            storage,
            name=name,
            payload=expected if local_state == "same" else b'{"output":"stale-a"}\n',
        )
    hit = lookup(source, target, storage).hit
    assert hit is not None

    assert target.repo.complete_memo_hit(hit_request(target, hit), hit.rows, storage) is True

    job_dir = target.repo.data_dir / "jobs" / target.job_id
    for name in outputs:
        assert (job_dir / name).read_bytes() == f'{{"output":"{name}"}}\n'.encode()
    assert list(job_dir.glob(".memo-hit-*")) == []
    assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "completed"


@pytest.mark.parametrize("failure", ["hash", "get"])
def test_target_corruption_before_local_staging_defers_without_replacing_stale_bytes(
    job_db: JobQueries, tmp_path: Path, failure: str
) -> None:
    storage = _FailReadStorage() if failure == "get" else FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    stale = b'{"output":"stale-a"}\n'
    seed_stale_output(target, storage, payload=stale)
    hit = lookup(source, target, storage).hit
    assert hit is not None
    source_key = str(hit.entry["objects"][0]["storage_key"])
    source_bytes = storage.objects[source_key]
    if failure == "get":
        storage.fail_read = hit.target_keys[0]
    else:
        storage.objects[hit.target_keys[0]] = b"X" * len(storage.objects[hit.target_keys[0]])

    with pytest.raises(MemoHitTargetUnavailable, match="local staging"):
        target.repo.complete_memo_hit(hit_request(target, hit), hit.rows, storage)

    job_dir = target.repo.data_dir / "jobs" / target.job_id
    assert (job_dir / "out.json").read_bytes() == stale
    assert list(job_dir.glob(".memo-hit-*")) == []
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s and node_key=%s",
                (target.job_id, target.node.key),
            ).fetchone()["n"]
            == 0
        )
    assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "pending"
    discard_memo_copied_objects(storage, hit.target_keys)
    assert storage.objects[source_key] == source_bytes


def test_nested_declaration_conflict_fails_before_claim_or_local_changes(
    job_db: JobQueries, tmp_path: Path
) -> None:
    outputs = ("reports", "reports/out.json")
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage, outputs=outputs)
    target = target_case(source, job_db, tmp_path, outputs=outputs)
    hit = lookup(source, target, storage).hit
    assert hit is not None

    with pytest.raises(MemoHitTargetUnavailable, match="local staging"):
        target.repo.complete_memo_hit(hit_request(target, hit), hit.rows, storage)

    job_dir = target.repo.data_dir / "jobs" / target.job_id
    assert not (job_dir / "reports").exists()
    assert list(job_dir.glob(".memo-hit-*")) == []
    assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "pending"
    discard_memo_copied_objects(storage, hit.target_keys)


def test_existing_file_ancestor_fails_before_claim_and_preserves_blocker(
    job_db: JobQueries, tmp_path: Path
) -> None:
    outputs = ("reports/out.json",)
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage, outputs=outputs)
    target = target_case(source, job_db, tmp_path, outputs=outputs)
    seed_stale_output(target, storage, name="reports", payload=b"blocker")
    hit = lookup(source, target, storage).hit
    assert hit is not None

    with pytest.raises(MemoHitTargetUnavailable, match="local staging"):
        target.repo.complete_memo_hit(hit_request(target, hit), hit.rows, storage)

    job_dir = target.repo.data_dir / "jobs" / target.job_id
    assert (job_dir / "reports").read_bytes() == b"blocker"
    assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "pending"
    discard_memo_copied_objects(storage, hit.target_keys)


def test_second_local_replace_failure_rolls_back_files_and_entire_publication(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outputs = ("a.json", "b.json")
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage, outputs=outputs)
    target = target_case(source, job_db, tmp_path, outputs=outputs)
    old = {name: f"old-{name}".encode() for name in outputs}
    for name, payload in old.items():
        seed_stale_output(target, storage, name=name, payload=payload)
    hit = lookup(source, target, storage).hit
    assert hit is not None
    original_replace = _file_promotion._replace_file
    calls = 0

    def fail_second_output(source_path, target_path):
        nonlocal calls
        calls += 1
        if calls == 4:
            raise OSError("injected second local output replace failure")
        return original_replace(source_path, target_path)

    monkeypatch.setattr(_file_promotion, "_replace_file", fail_second_output)
    with pytest.raises(_lease_memo_hit.MemoHitCompletionRejected, match="local file promotion"):
        target.repo.complete_memo_hit(hit_request(target, hit), hit.rows, storage)

    job_dir = target.repo.data_dir / "jobs" / target.job_id
    for name, payload in old.items():
        assert (job_dir / name).read_bytes() == payload
    assert list(job_dir.glob(".memo-hit-*")) == []
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s and node_key=%s",
                (target.job_id, target.node.key),
            ).fetchone()["n"]
            == 0
        )
    assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "pending"
    discard_memo_copied_objects(storage, hit.target_keys)


def test_hit_promotes_into_the_configured_job_storage_dir(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    with job_db.write() as conn:
        conn.execute(
            "update jobs set storage_dir=%s where id=%s",
            (f"jobs/{target.workspace_id}/{target.job_id}", target.job_id),
        )
    seed_stale_output(target, storage)
    hit = lookup(source, target, storage).hit
    assert hit is not None

    assert target.repo.complete_memo_hit(hit_request(target, hit), hit.rows, storage) is True

    sharded = target.repo.data_dir / "jobs" / target.workspace_id / target.job_id
    assert (sharded / "out.json").read_bytes() == b'{"output":"out.json"}\n'
    assert not (target.repo.data_dir / "jobs" / target.job_id / "out.json").exists()


def test_dispatch_cancellation_after_copy_rejects_claim_without_touching_local_outputs(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    seed_stale_output(target, storage)
    hit = lookup(source, target, storage).hit
    assert hit is not None
    with job_db.write() as conn:
        conn.execute(
            "update jobs set status='paused', execution_paused=1,"
            " pause_reason='run_batch_cancelled' where id=%s",
            (target.job_id,),
        )

    assert target.repo.complete_memo_hit(hit_request(target, hit), hit.rows, storage) is False

    job_dir = target.repo.data_dir / "jobs" / target.job_id
    assert (job_dir / "out.json").read_bytes() == b'{"output":"stale-a"}\n'
    assert list(job_dir.glob(".memo-hit-*")) == []
    discard_memo_copied_objects(storage, hit.target_keys)


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("name", [".out.json", "nested/.hidden/out.json"])
def test_hidden_output_hit_promotes_real_bytes_for_conditional_downstream(
    job_db: JobQueries, tmp_path: Path, name: str, compressed: bool
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage, outputs=(name,), compressed=compressed)
    target = target_case(source, job_db, tmp_path, outputs=(f"./{name}",))
    seed_stale_output(target, storage, name=name)
    hit = lookup(source, target, storage).hit
    assert hit is not None

    assert target.repo.complete_memo_hit(hit_request(target, hit), hit.rows, storage) is True

    job_dir = target.repo.data_dir / "jobs" / target.job_id
    assert (job_dir / name).read_bytes() == f'{{"output":"{name}"}}\n'.encode()
    definition = workflow_definition_from_mapping(
        {
            "key": target.workspace_id,
            "label": "Hidden memo output",
            "nodes": {
                "_start": {"type": "start"},
                "step": {"type": "code", "outputs": [name]},
                "downstream": {"type": "code", "inputs": [name], "outputs": ["final.json"]},
            },
            "edges": [
                {"from": "_start", "to": "step"},
                {
                    "from": "step",
                    "to": "downstream",
                    "when": {"artifact": name, "path": "$.output", "equals": name},
                },
            ],
        }
    )
    branches = evaluate_branches(
        definition, {"step": "completed", "downstream": "pending"}, job_dir
    )
    assert "downstream" not in branches.not_applicable


def test_output_declaration_normalization_preserves_order_and_fails_closed() -> None:
    assert declared_names_in_order(("b.json", "./a.json", "b.json")) == (
        "b.json",
        "a.json",
        "b.json",
    )
    with pytest.raises(ValueError, match="unsafe artifact name"):
        declared_names_in_order(("../escape.json",))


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
    job_dir = target.repo.data_dir / "jobs" / target.job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "out.json").write_bytes(b"next-generation")

    assert (
        target.repo.complete_memo_hit(hit_request(target, first.hit), first.hit.rows, storage)
        is False
    )
    assert (job_dir / "out.json").read_bytes() == b"next-generation"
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
    assert (job_dir / "out.json").read_bytes() == b'{"output":"out.json"}\n'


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
    job_dir = target.repo.data_dir / "jobs" / target.job_id
    assert (job_dir / "out.json").read_bytes() == b'{"output":"out.json"}\n'
    assert list(job_dir.glob(".memo-hit-*")) == []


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
