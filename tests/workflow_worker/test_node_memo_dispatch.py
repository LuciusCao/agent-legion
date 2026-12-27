from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from server.app.executors.code import CodeExecutor
from server.app.executors.models import MemoHitTargetUnavailable
from server.app.jobs import JobQueries
from server.app.services.connection_tokens import ConnectionTokenService
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.node_memo_fingerprint import declared_names_in_order
from server.app.storage_paths import resolve_job_dir
from server.app.workflow_worker import code_memo_claim
from server.app.workflow_worker.code_memo_claim import try_claim_code_memo_or_worker
from server.app.workflow_worker.input_hydration import hydrate_job_artifacts
from server.app.workflow_worker.ready_cache import evaluate_job_ready
from server.app.workflows.definition import workflow_definition_from_mapping
from server.app.workflows.workflow_branching import evaluate_branches
from tests.executors.node_memo_hit_helpers import (
    completed_case,
    seed_stale_output,
    target_case,
)
from tests.executors.node_memo_store_helpers import SCHEMA, MemoCase, _entries
from tests.fakes.storage import FakeObjectStorage


class _FlakyHeadStorage(FakeObjectStorage):
    unavailable = True

    def head_object(self, storage_key: str):
        if self.unavailable:
            raise TimeoutError("injected storage outage")
        return super().head_object(storage_key)


def _align_config(*cases: MemoCase) -> None:
    for case in cases:
        case.node = replace(case.node, config_schema=dict(SCHEMA))


def _worker(target: MemoCase, storage, *, remote: bool) -> SimpleNamespace:
    dispatch = None
    if remote:
        dispatch = SimpleNamespace(
            is_in_flight=lambda *args: False,
            broker=SimpleNamespace(has_active_request=lambda *args, **kwargs: False),
        )
    return SimpleNamespace(
        job_db=target.job_db,
        leases=target.repo,
        settings=SimpleNamespace(
            config={},
            executor_runtime=SimpleNamespace(
                code_capacity=0,
                lease_ttl_seconds=60,
                workflows=SimpleNamespace(custom_nodes_enabled=True),
            ),
        ),
        state=SimpleNamespace(batch_payload_cache={}, secret_memo={}, node_code_cache={}),
        artifact_object_store=JobArtifactObjectStore(target.job_db, storage),
        code_dispatch=dispatch,
    )


def _call(worker, target: MemoCase, *, force: bool = False) -> bool:
    job = target.job_db.get_job(target.job_id)
    assert job is not None
    return try_claim_code_memo_or_worker(
        worker,
        {"id": target.workspace_id, "node_config": {}},
        job,
        target.node,
        target.repo.data_dir / "jobs" / target.job_id,
        target.repo.data_dir / "logs" / "node.log",
        tuple(target.node.inputs),
        target.workspace_id,
        "code",
        None,
        None,
        None,
        execution_generation=0,
        force_recompute=force,
    )


def _forbid_execution(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    calls = {"worker": 0, "sandbox": 0, "http": 0}

    def worker_call(*args, **kwargs):
        calls["worker"] += 1
        raise AssertionError("Worker routing must not be reached")

    def sandbox_call(*args, **kwargs):
        calls["sandbox"] += 1
        raise AssertionError("sandbox must not be reached")

    def http_call(*args, **kwargs):
        calls["http"] += 1
        raise AssertionError("business HTTP must not be reached")

    monkeypatch.setattr(code_memo_claim, "try_claim_code_worker_node", worker_call)
    monkeypatch.setattr(CodeExecutor, "execute", sandbox_call)
    monkeypatch.setattr(ConnectionTokenService, "runtime_config_resolved", http_call)
    monkeypatch.setattr(ConnectionTokenService, "runtime_config", http_call)
    monkeypatch.setattr(requests, "get", http_call)
    monkeypatch.setattr(requests, "post", http_call)
    return calls


@pytest.mark.parametrize("declared_output", ["out.json", "./out.json", ".out.json", "./.out.json"])
@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("remote", [False, True])
def test_local_and_worker_eligible_hit_have_zero_real_execution(
    job_db: JobQueries,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    remote: bool,
    declared_output: str,
    compressed: bool,
) -> None:
    storage = FakeObjectStorage()
    normalized = declared_names_in_order((declared_output,))[0]
    source = completed_case(
        job_db,
        tmp_path,
        storage,
        outputs=(normalized,),
        compressed=compressed,
        production_upload=not compressed,
    )
    target = target_case(source, job_db, tmp_path, outputs=(declared_output,))
    _align_config(source, target)
    worker = _worker(target, storage, remote=remote)
    calls = _forbid_execution(monkeypatch)

    assert _call(worker, target) is True

    assert calls == {"worker": 0, "sandbox": 0, "http": 0}
    with job_db.read() as conn:
        node = conn.execute(
            "select status from job_nodes where job_id=%s", (target.job_id,)
        ).fetchone()
        run = conn.execute(
            "select runner, config_snapshot_json from node_runs where job_id=%s"
            " order by id desc limit 1",
            (target.job_id,),
        ).fetchone()
        rows = conn.execute(
            "select name, storage_key from job_artifacts where job_id=%s", (target.job_id,)
        ).fetchall()
    assert node["status"] == "completed" and run["runner"] == "memo_hit"
    assert len(rows) == 1 and rows[0]["name"] == normalized
    assert rows[0]["storage_key"] in storage.objects
    job_dir = target.repo.data_dir / "jobs" / target.job_id
    assert (job_dir / normalized).read_bytes() == f'{{"output":"{normalized}"}}\n'.encode()
    reuse = json.loads(run["config_snapshot_json"])["_node_memo"]["reuse"]
    assert reuse["source_job_id"] == source.job_id
    assert len(_entries(source)) == 1


@pytest.mark.parametrize("remote", [False, True])
def test_defer_has_zero_side_effects_and_recovers_without_executing_as_miss(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remote: bool
) -> None:
    storage = _FlakyHeadStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    _align_config(source, target)
    worker = _worker(target, storage, remote=remote)
    calls = _forbid_execution(monkeypatch)
    old_entry = _entries(source)[0]

    assert _call(worker, target) is True

    assert calls == {"worker": 0, "sandbox": 0, "http": 0}
    assert _entries(source)[0]["updated_at"] == old_entry["updated_at"]
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select status from job_nodes where job_id=%s", (target.job_id,)
            ).fetchone()["status"]
            == "pending"
        )
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s", (target.job_id,)
            ).fetchone()["n"]
            == 0
        )
        assert conn.execute("select count(*) as n from node_memo_entries").fetchone()["n"] == 1
        assert conn.execute("select count(*) as n from node_memo_object_refs").fetchone()["n"] == 1
    events = job_db.list_latest_job_node_memo_events(target.job_id)
    assert len(events) == 1
    assert events[0]["event"] == "memo_cache_defer"
    assert events[0]["node_run_id"] is None
    assert events[0]["node_execution_started"] is False
    assert events[0]["worker_claim_count"] == 0
    assert events[0]["sandbox_start_count"] == 0
    assert events[0]["business_external_http_count"] == 0
    storage.unavailable = False
    assert _call(worker, target) is True
    assert calls == {"worker": 0, "sandbox": 0, "http": 0}
    assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "completed"


def test_defer_event_store_outage_does_not_authorize_execution(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _FlakyHeadStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    _align_config(source, target)
    worker = _worker(target, storage, remote=False)
    calls = _forbid_execution(monkeypatch)

    def event_store_outage(event):
        raise TimeoutError("injected operational event store outage")

    monkeypatch.setattr(job_db, "record_node_memo_event", event_store_outage)
    assert _call(worker, target) is True

    assert calls == {"worker": 0, "sandbox": 0, "http": 0}
    assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "pending"
    assert job_db.list_latest_job_node_memo_events(target.job_id) == []


def test_force_and_quality_replay_bypass_lookup(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    _align_config(source, target)
    worker = _worker(target, storage, remote=True)
    downstream = []
    monkeypatch.setattr(
        code_memo_claim,
        "try_claim_code_worker_node",
        lambda *args, **kwargs: downstream.append(1) or True,
    )

    def lookup_must_not_run(*args, **kwargs):
        raise AssertionError("memo lookup must be bypassed")

    monkeypatch.setattr(job_db, "list_node_memo_lookup_entries", lookup_must_not_run)
    assert _call(worker, target, force=True) is True
    with job_db.write() as conn:
        conn.execute(
            "insert into runs(id, workspace_id, source_kind, frozen_pins_json)"
            " values ('quality-hit-bypass', %s, 'quality', %s)",
            (target.workspace_id, json.dumps({"quality_replay": {"replay_id": "quality"}})),
        )
        conn.execute(
            "update jobs set run_id='quality-hit-bypass', status='queued' where id=%s",
            (target.job_id,),
        )
    worker.state.batch_payload_cache.clear()
    assert _call(worker, target) is True
    assert len(downstream) == 2
    assert len(_entries(source)) == 1


@pytest.mark.parametrize("committed", [False, True])
def test_completion_ack_unknown_reconciles_commit_halves_before_cleanup(
    job_db: JobQueries,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    committed: bool,
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    _align_config(source, target)
    worker = _worker(target, storage, remote=False)
    calls = _forbid_execution(monkeypatch)
    original = worker.leases.complete_memo_hit

    def completion_with_unknown_response(request, rows, storage):
        if committed:
            assert original(request, rows, storage) is True
        raise TimeoutError("injected commit/response ambiguity")

    monkeypatch.setattr(worker.leases, "complete_memo_hit", completion_with_unknown_response)
    source_keys = set(storage.objects)
    caplog.set_level("INFO")

    assert _call(worker, target) is True

    new_keys = set(storage.objects) - source_keys
    assert new_keys
    assert calls == {"worker": 0, "sandbox": 0, "http": 0}
    with job_db.read() as conn:
        rows = conn.execute(
            "select storage_key from job_artifacts where job_id=%s", (target.job_id,)
        ).fetchall()
        node = conn.execute(
            "select status from job_nodes where job_id=%s", (target.job_id,)
        ).fetchone()
    assert node["status"] == ("completed" if committed else "pending")
    assert len(rows) == (1 if committed else 0)
    if committed:
        assert rows[0]["storage_key"] in new_keys
    events = [
        record.event_metadata["event"]
        for record in caplog.records
        if hasattr(record, "event_metadata")
    ]
    assert events[-1] == ("memo_cache_hit" if committed else "memo_cache_publication_unknown")
    assert "memo_cache_defer" not in events
    assert len(_entries(source)) == 1
    if committed:
        job_dir = target.repo.data_dir / "jobs" / target.job_id
        assert (job_dir / "out.json").read_bytes() == b'{"output":"out.json"}\n'
        return

    monkeypatch.setattr(worker.leases, "complete_memo_hit", original)
    assert _call(worker, target) is True
    retry_keys = set(storage.objects) - source_keys - new_keys
    assert len(retry_keys) == 1
    assert new_keys.issubset(storage.objects)
    with job_db.read() as conn:
        retry_rows = conn.execute(
            "select storage_key from job_artifacts where job_id=%s", (target.job_id,)
        ).fetchall()
    assert len(retry_rows) == 1
    assert retry_rows[0]["storage_key"] in retry_keys
    assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "completed"


def test_active_worker_request_skips_lookup_and_hit_completion(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    _align_config(source, target)
    worker = _worker(target, storage, remote=True)
    worker.code_dispatch.broker.has_active_request = lambda *args, **kwargs: True
    calls = _forbid_execution(monkeypatch)

    def lookup_must_not_run(*args, **kwargs):
        raise AssertionError("active Worker ownership must bypass memo lookup")

    monkeypatch.setattr(job_db, "list_node_memo_lookup_entries", lookup_must_not_run)

    assert _call(worker, target) is True
    assert calls == {"worker": 0, "sandbox": 0, "http": 0}
    assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "pending"
    assert len(_entries(source)) == 1


def test_duplicate_hit_loser_is_superseded_not_storage_defer(
    job_db: JobQueries,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    _align_config(source, target)
    worker = _worker(target, storage, remote=False)
    calls = _forbid_execution(monkeypatch)
    caplog.set_level("INFO")

    assert _call(worker, target) is True
    committed_keys = set(storage.objects)
    caplog.clear()
    assert _call(worker, target) is True

    assert set(storage.objects) == committed_keys
    assert calls == {"worker": 0, "sandbox": 0, "http": 0}
    events = [
        record.event_metadata["event"]
        for record in caplog.records
        if hasattr(record, "event_metadata")
    ]
    assert events[-1] == "memo_cache_superseded"
    assert "memo_cache_defer" not in events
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
    assert len(_entries(source)) == 1


def test_reconciliation_failure_is_publication_unknown_and_preserves_keys(
    job_db: JobQueries,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    _align_config(source, target)
    worker = _worker(target, storage, remote=False)
    _forbid_execution(monkeypatch)
    source_keys = set(storage.objects)

    def publication_unavailable(*args, **kwargs):
        raise TimeoutError("injected publication ambiguity")

    monkeypatch.setattr(worker.leases, "complete_memo_hit", publication_unavailable)
    monkeypatch.setattr(job_db, "read_node_memo_publication", publication_unavailable)
    caplog.set_level("INFO")

    assert _call(worker, target) is True

    assert set(storage.objects) - source_keys
    events = [
        record.event_metadata["event"]
        for record in caplog.records
        if hasattr(record, "event_metadata")
    ]
    assert events[-1] == "memo_cache_publication_unknown"
    assert "memo_cache_defer" not in events
    assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "pending"
    persisted = job_db.list_latest_job_node_memo_events(target.job_id)
    assert [row["event"] for row in persisted] == ["memo_cache_publication_unknown"]
    assert persisted[0]["reason"] == "reconciliation_unavailable"


def test_malformed_replay_bypasses_lookup_and_missing_run_defers(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    _align_config(source, target)
    worker = _worker(target, storage, remote=True)
    downstream = []
    monkeypatch.setattr(
        code_memo_claim,
        "try_claim_code_worker_node",
        lambda *args, **kwargs: downstream.append(1) or True,
    )

    def lookup_must_not_run(*args, **kwargs):
        raise AssertionError("replay identity must be resolved before memo lookup")

    monkeypatch.setattr(job_db, "list_node_memo_lookup_entries", lookup_must_not_run)
    for index, pins in enumerate(("not-json", "[]")):
        run_id = f"malformed-replay-{index}"
        with job_db.write() as conn:
            conn.execute(
                "insert into runs(id, workspace_id, source_kind, frozen_pins_json)"
                " values (%s, %s, 'quality', %s)",
                (run_id, target.workspace_id, pins),
            )
            conn.execute(
                "update jobs set run_id=%s, status='queued' where id=%s",
                (run_id, target.job_id),
            )
        worker.state.batch_payload_cache.clear()
        assert _call(worker, target) is True
    assert len(downstream) == 2

    def execution_must_not_start(*args, **kwargs):
        raise AssertionError("missing run identity must defer before execution")

    monkeypatch.setattr(code_memo_claim, "try_claim_code_worker_node", execution_must_not_start)
    with job_db.write() as conn:
        conn.execute("update jobs set run_id='missing-run' where id=%s", (target.job_id,))
    worker.state.batch_payload_cache.clear()
    assert _call(worker, target) is True
    assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "pending"
    assert len(_entries(source)) == 1


@pytest.mark.parametrize("remote", [False, True])
def test_memo_hit_replaces_stale_local_output_before_conditional_downstream(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remote: bool
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    _align_config(source, target)
    worker = _worker(target, storage, remote=remote)
    _forbid_execution(monkeypatch)
    definition = workflow_definition_from_mapping(
        {
            "key": target.workspace_id,
            "label": "Memo downstream",
            "nodes": {
                "_start": {"type": "start"},
                "a": {"type": "code", "outputs": ["out.json"]},
                "step": {
                    "type": "code",
                    "memoize": True,
                    "outputs": ["out.json"],
                    "config_schema": {
                        "type": "object",
                        "properties": {"language": {"type": "string", "default": "zh"}},
                    },
                },
                "downstream": {
                    "type": "code",
                    "inputs": ["out.json"],
                    "outputs": ["final.json"],
                },
            },
            "edges": [
                {"from": "_start", "to": "a"},
                {"from": "a", "to": "step"},
                {
                    "from": "step",
                    "to": "downstream",
                    "when": {"artifact": "out.json", "path": "$.output", "equals": "out.json"},
                },
            ],
        }
    )
    job = job_db.get_job(target.job_id)
    settings = SimpleNamespace(jobs_dir=tmp_path / "jobs")
    job_dir = resolve_job_dir(job, settings.jobs_dir)
    seed_stale_output(target, storage)

    def candidates(statuses):
        branches = evaluate_branches(definition, dict(statuses), job_dir)
        return evaluate_job_ready(
            SimpleNamespace(settings=settings),
            definition,
            job,
            dict(statuses),
            branch_not_applicable=branches.not_applicable,
            pending_shard_nodes=set(),
        )

    assert "downstream" not in {
        candidate.node.key
        for candidate in candidates({"a": "completed", "step": "pending", "downstream": "pending"})
    }
    assert _call(worker, target) is True
    statuses = {"a": "completed", "step": "completed", "downstream": "pending"}
    assert (
        hydrate_job_artifacts(
            worker.artifact_object_store,
            job_db,
            job_id=target.job_id,
            job_dir=job_dir,
            definition=definition,
            node_statuses=statuses,
        )
        == set()
    )
    assert (job_dir / "out.json").read_bytes() == b'{"output":"out.json"}\n'
    assert "downstream" in {candidate.node.key for candidate in candidates(statuses)}


def test_deterministic_miss_executes_normally_with_object_storage_disabled(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path, inputs=("input.json",))
    _align_config(source, target)
    worker = _worker(target, storage, remote=True)
    worker.artifact_object_store = None
    job_dir = target.repo.data_dir / "jobs" / target.job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "input.json").write_bytes(b"input:input.json")
    downstream = []
    monkeypatch.setattr(
        code_memo_claim,
        "try_claim_code_worker_node",
        lambda *args, **kwargs: downstream.append(1) or True,
    )

    assert _call(worker, target) is True

    assert downstream == [1]
    assert storage.copy_calls == [] and storage.opened == 0
    assert len(_entries(source)) == 1
    persisted = job_db.list_latest_job_node_memo_events(target.job_id)
    assert [row["event"] for row in persisted] == ["memo_cache_miss"]
    assert persisted[0]["reason"] == "no_active_entry"
    assert persisted[0]["node_execution_started"] is False


def test_target_revalidation_failure_is_prepublication_defer(
    job_db: JobQueries,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    _align_config(source, target)
    worker = _worker(target, storage, remote=False)
    calls = _forbid_execution(monkeypatch)
    source_keys = set(storage.objects)

    def reject_target(*args, **kwargs):
        raise MemoHitTargetUnavailable("injected target revalidation failure")

    monkeypatch.setattr(worker.leases, "complete_memo_hit", reject_target)
    caplog.set_level("INFO")

    assert _call(worker, target) is True

    assert not set(storage.objects).difference(source_keys)
    assert calls == {"worker": 0, "sandbox": 0, "http": 0}
    events = [
        record.event_metadata for record in caplog.records if hasattr(record, "event_metadata")
    ]
    assert events[-1]["event"] == "memo_cache_defer"
    assert events[-1]["reason"] == "target_revalidation_failed"
    assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "pending"


def test_force_missing_run_defers_before_worker_sandbox_token_and_cache_write(
    job_db: JobQueries,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    _align_config(source, target)
    worker = _worker(target, storage, remote=True)
    calls = _forbid_execution(monkeypatch)
    with job_db.write() as conn:
        conn.execute("update jobs set run_id='missing-run' where id=%s", (target.job_id,))
    caplog.set_level("INFO")

    assert _call(worker, target, force=True) is True

    assert calls == {"worker": 0, "sandbox": 0, "http": 0}
    assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "pending"
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s", (target.job_id,)
            ).fetchone()["n"]
            == 0
        )
        assert conn.execute("select count(*) as n from node_memo_entries").fetchone()["n"] == 1
        assert conn.execute("select count(*) as n from node_memo_object_refs").fetchone()["n"] == 1
    events = [
        record.event_metadata for record in caplog.records if hasattr(record, "event_metadata")
    ]
    assert events[-1]["event"] == "memo_cache_defer"
    assert events[-1]["reason"] == "run_identity_unavailable"


@pytest.mark.parametrize(
    "pins", [json.dumps({"quality_replay": {"replay_id": "forced"}}), "not-json", "[]"]
)
def test_force_replay_runs_frozen_path_without_lookup_or_store(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pins: str
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    _align_config(source, target)
    worker = _worker(target, storage, remote=True)
    downstream = []
    monkeypatch.setattr(
        code_memo_claim,
        "try_claim_code_worker_node",
        lambda *args, **kwargs: downstream.append(1) or True,
    )

    def lookup_must_not_run(*args, **kwargs):
        raise AssertionError("forced replay must bypass memo lookup")

    monkeypatch.setattr(job_db, "list_node_memo_lookup_entries", lookup_must_not_run)
    with job_db.write() as conn:
        conn.execute(
            "insert into runs(id, workspace_id, source_kind, frozen_pins_json)"
            " values ('forced-replay', %s, 'quality', %s)",
            (target.workspace_id, pins),
        )
        conn.execute("update jobs set run_id='forced-replay' where id=%s", (target.job_id,))

    assert _call(worker, target, force=True) is True

    assert downstream == [1]
    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from node_memo_entries").fetchone()["n"] == 1
        assert conn.execute("select count(*) as n from node_memo_object_refs").fetchone()["n"] == 1
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s", (target.job_id,)
            ).fetchone()["n"]
            == 0
        )


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("remote", [False, True])
def test_multi_output_hit_hydrates_every_downstream_input_after_commit(
    job_db: JobQueries,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    compressed: bool,
    remote: bool,
) -> None:
    outputs = ("a.json", "b.json")
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage, outputs=outputs, compressed=compressed)
    target = target_case(source, job_db, tmp_path, outputs=outputs)
    _align_config(source, target)
    worker = _worker(target, storage, remote=remote)
    calls = _forbid_execution(monkeypatch)
    definition = workflow_definition_from_mapping(
        {
            "key": target.workspace_id,
            "label": "Memo multi-output downstream",
            "nodes": {
                "_start": {"type": "start"},
                "step": {
                    "type": "code",
                    "memoize": True,
                    "outputs": list(outputs),
                    "config_schema": {
                        "type": "object",
                        "properties": {"language": {"type": "string", "default": "zh"}},
                    },
                },
                "downstream": {
                    "type": "code",
                    "inputs": list(outputs),
                    "outputs": ["final.json"],
                },
            },
            "edges": [
                {"from": "_start", "to": "step"},
                {
                    "from": "step",
                    "to": "downstream",
                    "when": {"artifact": "b.json", "path": "$.output", "equals": "b.json"},
                },
            ],
        }
    )
    job = job_db.get_job(target.job_id)
    settings = SimpleNamespace(jobs_dir=tmp_path / "jobs")
    job_dir = resolve_job_dir(job, settings.jobs_dir)

    def candidates(statuses):
        branches = evaluate_branches(definition, dict(statuses), job_dir)
        return evaluate_job_ready(
            SimpleNamespace(settings=settings),
            definition,
            job,
            dict(statuses),
            branch_not_applicable=branches.not_applicable,
            pending_shard_nodes=set(),
        )

    assert "downstream" not in {
        candidate.node.key for candidate in candidates({"step": "pending", "downstream": "pending"})
    }

    assert _call(worker, target) is True

    assert calls == {"worker": 0, "sandbox": 0, "http": 0}
    with job_db.read() as conn:
        rows = conn.execute(
            "select name, storage_key from job_artifacts where job_id=%s order by name",
            (target.job_id,),
        ).fetchall()
    assert [row["name"] for row in rows] == list(outputs)
    assert len({row["storage_key"] for row in rows}) == 2
    statuses = {"step": "completed", "downstream": "pending"}
    assert (
        hydrate_job_artifacts(
            worker.artifact_object_store,
            job_db,
            job_id=target.job_id,
            job_dir=job_dir,
            definition=definition,
            node_statuses=statuses,
        )
        == set()
    )
    for name in outputs:
        assert (job_dir / name).read_bytes() == f'{{"output":"{name}"}}\n'.encode()
    assert "downstream" in {candidate.node.key for candidate in candidates(statuses)}
