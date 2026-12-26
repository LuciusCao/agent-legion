from __future__ import annotations

import hashlib
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import pytest

from server.app.agent_control import completion_staged
from server.app.agent_control.completion import AgentCompletionHandler, AgentOutcome
from server.app.executors._lease_control import lock_job_mutation_and_read_generation
from server.app.executors._lease_finish_batch import finish_many
from server.app.executors._lease_lifecycle import finish_lease
from server.app.executors.leases import ExecutorLeaseRepository
from server.app.executors.models import (
    ClaimedExecution,
    ExecutionContext,
    ExecutionResult,
    LeaseClaimRequest,
)
from server.app.executors.runtime import ExecutionRuntime
from server.app.jobs import JobQueries
from server.app.jobs.queries.node_memo import NodeMemoQueriesMixin, probe_node_memo_object_refs
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.node_codes import NodeCodeService
from server.app.services.node_execution_config import merge_reserved_execution_schema
from server.app.services.node_memo import (
    attach_node_memo_audit,
    freeze_node_memo_audit,
    frozen_node_memo_config,
)
from server.app.services.node_memo_fingerprint import build_fingerprint
from server.app.workflows.definition import workflow_definition_from_mapping
from server.app.workflows.revision_format import serialize_definition
from tests.fakes.storage import FakeObjectStorage

CODE = "def run(ctx):\n    return None\n"
CODE_HASH = hashlib.sha256(CODE.encode()).hexdigest()
SCHEMA = merge_reserved_execution_schema(
    {"type": "object", "properties": {"language": {"type": "string", "default": "zh"}}}
)


@dataclass
class MemoCase:
    repo: ExecutorLeaseRepository
    job_db: JobQueries
    workspace_id: str
    job_id: str
    node: object
    claimed: ClaimedExecution
    effective_config: dict
    input_refs: tuple[tuple[str, str], ...]


def _case(
    job_db: JobQueries,
    tmp_path: Path,
    *,
    code: str = CODE,
    memoize: bool = True,
    inputs: tuple[str, ...] = (),
    outputs: tuple[str, ...] = ("out.json",),
) -> MemoCase:
    suffix = uuid.uuid4().hex[:12]
    workspace_id = f"memo-{suffix}"
    job_id = f"job-{suffix}"
    node_key = "step"
    raw = {
        "key": workspace_id,
        "label": "Memo",
        "nodes": {
            "_start": {"type": "start"},
            node_key: {
                "type": "code",
                "memoize": memoize,
                "inputs": list(inputs),
                "outputs": list(outputs),
            },
        },
        "edges": [{"from": "_start", "to": node_key}],
    }
    definition = workflow_definition_from_mapping(raw)
    snapshot = serialize_definition(definition)
    node = definition.nodes[node_key]
    with job_db.write() as conn:
        conn.execute("insert into workspaces(id, name) values (%s, %s)", (workspace_id, "Memo"))
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id,"
            " workflow_definition_snapshot_json, frozen_config_json)"
            " values (%s, %s, 'test', %s, %s, '{}')",
            (job_id, workspace_id, job_id, snapshot),
        )
        conn.execute(
            "insert into job_nodes(job_id, node_key, status) values (%s, %s, 'pending')",
            (job_id, node_key),
        )
    code_service = NodeCodeService(job_db.dsn_identity)
    code_service.save_draft(workspace_id, workspace_id, node_key, code, "test")
    code_service.publish(workspace_id, workspace_id, node_key)
    effective_config = {"language": "zh", "timeout_seconds": 600, "sandbox_network": False}
    audit = freeze_node_memo_audit(
        job_db,
        node=node,
        config_schema=SCHEMA,
        effective_config=effective_config,
        workspace_id=workspace_id,
    )
    repo = ExecutorLeaseRepository(job_db, data_dir=tmp_path)
    claimed = repo.try_claim(
        LeaseClaimRequest(
            executor_id="code",
            global_capacity=10,
            workspace_id=workspace_id,
            job_id=job_id,
            workflow_key=workspace_id,
            node_key=node_key,
            capability="",
            local_node_limit=None,
            lease_ttl_seconds=60,
            log_path=str(tmp_path / "logs" / "node.log"),
            config_snapshot_json=attach_node_memo_audit("{}", audit),
            agent_definition_hash=hashlib.sha256(code.encode()).hexdigest(),
        )
    )
    assert claimed is not None
    input_refs = tuple(
        (name, "sha256:" + hashlib.sha256(f"input:{name}".encode()).hexdigest()) for name in inputs
    )
    return MemoCase(
        repo,
        job_db,
        workspace_id,
        job_id,
        node,
        claimed,
        effective_config,
        input_refs,
    )


def _result(case: MemoCase, status: str = "completed", **changes) -> ExecutionResult:
    values = {
        "status": status,
        "exit_code": 0 if status == "completed" else 1,
        "produced_artifacts": tuple(case.node.outputs) if status == "completed" else (),
        "node_memo_input_refs": case.input_refs,
    }
    values.update(changes)
    return ExecutionResult(**values)


def _authority(case: MemoCase, name: str = "out.json", payload: bytes = b'{"ok":true}\n') -> dict:
    content_hash = hashlib.sha256(payload).hexdigest()
    version = hashlib.sha256(case.job_id.encode() + name.encode() + payload).hexdigest()[:32]
    row = {
        "name": name,
        "storage_key": f"jobs/{case.workspace_id}/{case.job_id}/.v/{version}/{name}",
        "size_bytes": len(payload),
        "content_hash": content_hash,
    }
    with case.job_db.write() as conn:
        conn.execute(
            "insert into job_artifacts(job_id, node_key, name, storage_key, size_bytes,"
            " content_hash) values (%s, %s, %s, %s, %s, %s)",
            (case.job_id, case.node.key, name, row["storage_key"], len(payload), content_hash),
        )
    return row


def _entries(case: MemoCase) -> list[dict]:
    with case.job_db.read() as conn:
        return [
            dict(row)
            for row in conn.execute(
                "select * from node_memo_entries where workspace_id=%s order by created_at, id",
                (case.workspace_id,),
            ).fetchall()
        ]


def _counts(case: MemoCase) -> tuple[int, int]:
    with case.job_db.read() as conn:
        entries = conn.execute(
            "select count(*) as n from node_memo_entries where workspace_id=%s",
            (case.workspace_id,),
        ).fetchone()["n"]
        refs = conn.execute(
            "select count(*) as n from node_memo_object_refs where workspace_id=%s",
            (case.workspace_id,),
        ).fetchone()["n"]
    return int(entries), int(refs)


def test_success_stores_exact_fingerprint_and_gc_root_then_eviction_releases(
    job_db: JobQueries, tmp_path: Path
) -> None:
    case = _case(job_db, tmp_path, inputs=("input.json",))
    authority = _authority(case)

    assert case.repo.finish(case.claimed.lease_id, _result(case)) is True

    entries = _entries(case)
    assert len(entries) == 1
    supported, _, config = frozen_node_memo_config("{}")
    assert not supported
    with case.job_db.read() as conn:
        run = conn.execute(
            "select config_snapshot_json from node_runs where id=%s",
            (case.claimed.node_run_id,),
        ).fetchone()
    supported, _, config = frozen_node_memo_config(run["config_snapshot_json"])
    assert supported
    expected = build_fingerprint(
        workspace_id=case.workspace_id,
        node_key=case.node.key,
        code_hash=CODE_HASH,
        input_refs=case.input_refs,
        effective_config=config,
        declared_inputs=case.node.inputs,
        expected_outputs=case.node.outputs,
        capability=case.node.capability,
    )
    entry = entries[0]
    assert entry["fingerprint_hash"] == expected.fingerprint_hash
    assert entry["code_hash"] == expected.code_hash
    assert entry["input_hash"] == expected.input_hash
    assert entry["effective_config_hash"] == expected.effective_config_hash
    assert entry["source_execution_generation"] == 0
    with case.job_db.read() as conn:
        refs = conn.execute(
            "select storage_key, released_at from node_memo_object_refs where entry_id=%s",
            (entry["id"],),
        ).fetchall()
        assert len(refs) == 1 and refs[0]["released_at"] is None
        assert probe_node_memo_object_refs(conn, [authority["storage_key"]], ()) == {
            authority["storage_key"]
        }
    assert case.job_db.evict_node_memo_entry(case.workspace_id, entry["id"])
    with case.job_db.read() as conn:
        assert probe_node_memo_object_refs(conn, [authority["storage_key"]], ()) == set()


def test_failed_cancelled_output_validation_and_pending_spool_never_store(
    job_db: JobQueries, tmp_path: Path
) -> None:
    for status in ("failed", "cancelled"):
        case = _case(job_db, tmp_path)
        _authority(case)
        assert case.repo.finish(case.claimed.lease_id, _result(case, status)) is True
        assert _entries(case) == []
    spool = _case(job_db, tmp_path)
    assert _entries(spool) == []
    assert spool.repo.finish(spool.claimed.lease_id, _result(spool, "failed")) is True
    assert _entries(spool) == []


def test_missing_authority_and_unproven_outputs_skip_store_but_keep_success(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _case(job_db, tmp_path)
    called = False

    def unexpected(conn, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("memo creation must stay behind the authority gate")

    monkeypatch.setattr(NodeMemoQueriesMixin, "create_node_memo_entry_tx", unexpected)
    assert case.repo.finish(case.claimed.lease_id, _result(case)) is True
    assert not called and _entries(case) == []
    with case.job_db.read() as conn:
        assert conn.execute("select status from job_nodes").fetchone()["status"] == "completed"

    mismatch = _case(job_db, tmp_path)
    _authority(mismatch)
    assert mismatch.repo.finish(mismatch.claimed.lease_id, _result(mismatch, produced_artifacts=()))
    assert _entries(mismatch) == []


def test_authority_from_an_earlier_attempt_does_not_pass_the_completion_gate(
    job_db: JobQueries, tmp_path: Path
) -> None:
    case = _case(job_db, tmp_path)
    _authority(case)
    with case.job_db.write() as conn:
        conn.execute(
            "update job_artifacts set uploaded_at='2000-01-01 00:00:00+00' where job_id=%s",
            (case.job_id,),
        )
    assert case.repo.finish(case.claimed.lease_id, _result(case)) is True
    assert _entries(case) == []


def test_quality_replay_and_stale_generation_bypass_store(
    job_db: JobQueries, tmp_path: Path
) -> None:
    replay = _case(job_db, tmp_path)
    _authority(replay)
    with replay.job_db.write() as conn:
        conn.execute(
            "insert into runs(id, workspace_id, source_kind, frozen_pins_json)"
            " values (%s, %s, 'quality', %s)",
            (
                f"run-{replay.job_id}",
                replay.workspace_id,
                json.dumps({"quality_replay": {"replay_id": "replay-1"}}),
            ),
        )
        conn.execute(
            "update jobs set run_id=%s where id=%s", (f"run-{replay.job_id}", replay.job_id)
        )
    assert replay.repo.finish(replay.claimed.lease_id, _result(replay)) is True
    assert _entries(replay) == []

    stale = _case(job_db, tmp_path)
    _authority(stale)
    with stale.job_db.write() as conn:
        conn.execute("update jobs set execution_generation=1 where id=%s", (stale.job_id,))
    assert stale.repo.finish(stale.claimed.lease_id, _result(stale)) is True
    assert _entries(stale) == []


def test_store_failure_rolls_back_entry_and_refs_without_flipping_success(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _case(job_db, tmp_path)
    _authority(case)
    original = NodeMemoQueriesMixin.create_node_memo_entry_tx

    def fail_after_insert(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("injected memo store failure")

    monkeypatch.setattr(NodeMemoQueriesMixin, "create_node_memo_entry_tx", fail_after_insert)
    assert case.repo.finish(case.claimed.lease_id, _result(case)) is True
    assert _counts(case) == (0, 0)
    with case.job_db.read() as conn:
        assert conn.execute("select status from job_nodes").fetchone()["status"] == "completed"
        assert conn.execute("select status from node_runs").fetchone()["status"] == "completed"


def test_concurrent_duplicate_finish_creates_exactly_one_entry(
    job_db: JobQueries, tmp_path: Path
) -> None:
    case = _case(job_db, tmp_path)
    _authority(case)
    barrier = threading.Barrier(3)

    def finish() -> bool:
        barrier.wait(timeout=10)
        return case.repo.finish(case.claimed.lease_id, _result(case))

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(finish)
        second = pool.submit(finish)
        barrier.wait(timeout=10)
        outcomes = [first.result(timeout=20), second.result(timeout=20)]
    assert sorted(outcomes) == [False, True]
    assert len(_entries(case)) == 1
    assert _counts(case) == (1, 1)


def test_finish_and_rerun_serialize_on_job_mutation_lock(
    job_db: JobQueries, tmp_path: Path
) -> None:
    case = _case(job_db, tmp_path)
    _authority(case)
    locked = threading.Event()
    rerun_started = threading.Event()
    release = threading.Event()

    def finish() -> bool:
        with case.job_db.write() as conn:
            assert lock_job_mutation_and_read_generation(conn, case.job_id) == 0
            locked.set()
            assert release.wait(timeout=10)
            return finish_lease(
                conn,
                case.claimed.lease_id,
                _result(case),
                case.repo.data_dir,
            ).applied

    def rerun() -> None:
        rerun_started.set()
        with case.job_db.write() as conn:
            assert lock_job_mutation_and_read_generation(conn, case.job_id) == 0
            conn.execute("update jobs set execution_generation=1 where id=%s", (case.job_id,))

    with ThreadPoolExecutor(max_workers=2) as pool:
        finishing = pool.submit(finish)
        assert locked.wait(timeout=10)
        rerunning = pool.submit(rerun)
        assert rerun_started.wait(timeout=10)
        release.set()
        assert finishing.result(timeout=20) is True
        rerunning.result(timeout=20)
    entries = _entries(case)
    assert len(entries) == 1 and entries[0]["source_execution_generation"] == 0
    with case.job_db.read() as conn:
        assert (
            conn.execute(
                "select execution_generation from jobs where id=%s", (case.job_id,)
            ).fetchone()["execution_generation"]
            == 1
        )


def test_nondeterministic_code_finishes_successfully_without_store(
    job_db: JobQueries, tmp_path: Path
) -> None:
    case = _case(job_db, tmp_path, code="import random\n" + CODE)
    _authority(case)
    assert case.repo.finish(case.claimed.lease_id, _result(case)) is True
    assert _entries(case) == []


class _CompletedExecutor:
    def execute(self, context: ExecutionContext) -> ExecutionResult:
        return ExecutionResult(
            status="completed", exit_code=0, produced_artifacts=context.expected_outputs
        )


class _ArtifactRefs:
    def add_ref(self, *args) -> None:
        return None


def test_local_execution_runtime_freezes_actual_inputs_before_finish_store(
    job_db: JobQueries, tmp_path: Path
) -> None:
    case = _case(job_db, tmp_path, inputs=("input.json",))
    _authority(case)
    job = case.job_db.get_job(case.job_id)
    assert job is not None
    job_dir = tmp_path / "jobs" / case.workspace_id / case.job_id
    job_dir.mkdir(parents=True)
    (job_dir / "input.json").write_bytes(b"actual-input")
    context = ExecutionContext(
        execution_id=case.claimed.execution_id,
        lease_id=case.claimed.lease_id,
        node_run_id=case.claimed.node_run_id,
        executor_id="code",
        workspace_id=case.workspace_id,
        job_id=case.job_id,
        workflow_key=case.workspace_id,
        node_key=case.node.key,
        capability="",
        workspace={"id": case.workspace_id},
        job=job,
        job_dir=job_dir,
        log_path=tmp_path / "logs" / "node.log",
        inputs=tuple(case.node.inputs),
        expected_outputs=tuple(case.node.outputs),
        node_config=case.effective_config,
        node_code=CODE,
    )

    result = ExecutionRuntime(case.repo, _CompletedExecutor()).run(case.claimed, context)

    assert result is not None and result.status == "completed"
    expected_refs = (("input.json", "sha256:" + hashlib.sha256(b"actual-input").hexdigest()),)
    assert result.node_memo_input_refs == expected_refs
    assert len(_entries(case)) == 1


def test_local_sandbox_reads_frozen_view_when_producer_writes_between_copy_and_read(
    job_db: JobQueries, tmp_path: Path
) -> None:
    case = _case(job_db, tmp_path, inputs=("input.json",))
    _authority(case, payload=b"first")
    job = case.job_db.get_job(case.job_id)
    assert job is not None
    job_dir = tmp_path / "jobs" / case.workspace_id / case.job_id
    job_dir.mkdir(parents=True)
    (job_dir / "input.json").write_bytes(b"first")
    copied = threading.Event()
    read_original = threading.Event()

    class RacingExecutor:
        def execute(self, context: ExecutionContext) -> ExecutionResult:
            copied.set()
            assert read_original.wait(timeout=10)
            payload = (context.job_dir / "input.json").read_bytes()
            (context.job_dir / "out.json").write_bytes(payload)
            return ExecutionResult(
                status="completed", exit_code=0, produced_artifacts=context.expected_outputs
            )

    context = ExecutionContext(
        execution_id=case.claimed.execution_id,
        lease_id=case.claimed.lease_id,
        node_run_id=case.claimed.node_run_id,
        executor_id="code",
        workspace_id=case.workspace_id,
        job_id=case.job_id,
        workflow_key=case.workspace_id,
        node_key=case.node.key,
        capability="",
        workspace={"id": case.workspace_id},
        job=job,
        job_dir=job_dir,
        log_path=tmp_path / "logs" / "node.log",
        inputs=tuple(case.node.inputs),
        expected_outputs=tuple(case.node.outputs),
        node_config=case.effective_config,
        node_code=CODE,
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(
            ExecutionRuntime(case.repo, RacingExecutor()).run, case.claimed, context
        )
        assert copied.wait(timeout=10)
        (job_dir / "input.json").write_bytes(b"second")
        read_original.set()
        result = running.result(timeout=20)

    assert result is not None and result.status == "completed"
    assert (job_dir / "out.json").read_bytes() == b"first"
    assert (job_dir / "input.json").read_bytes() == b"second"
    assert result.node_memo_input_refs == (
        ("input.json", "sha256:" + hashlib.sha256(b"first").hexdigest()),
    )
    assert len(_entries(case)) == 1


def test_worker_staged_completion_stores_after_validation_and_authority_upload(
    job_db: JobQueries, tmp_path: Path
) -> None:
    case = _case(job_db, tmp_path, inputs=("input.json",))
    object_store = JobArtifactObjectStore(case.job_db.dsn_identity, FakeObjectStorage())
    handler = AgentCompletionHandler(
        case.repo,
        _ArtifactRefs(),
        tmp_path / "jobs",
        tmp_path / "bundles",
        object_store=object_store,
    )
    job = case.job_db.get_job(case.job_id)
    assert job is not None
    job_dir = tmp_path / "jobs" / case.workspace_id / case.job_id
    view_dir = tmp_path / "staging"
    view_dir.mkdir(parents=True)
    payload = b'{"worker":true}\n'
    (view_dir / "out.json").write_bytes(payload)
    job_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "kind": "code",
        "execution_id": case.claimed.execution_id,
        "expected_outputs": ["out.json"],
        "input_artifacts": dict(case.input_refs),
    }

    finished = completion_staged.finish_staged(
        handler,
        lease_id=case.claimed.lease_id,
        worker_id="worker",
        job_id=case.job_id,
        node_key=case.node.key,
        job=job,
        manifest=manifest,
        outcome=AgentOutcome(
            status="completed",
            exit_code=0,
            output_artifacts={"out.json": "sha256:" + hashlib.sha256(payload).hexdigest()},
        ),
        job_dir=job_dir,
        view_dir=view_dir,
        expected=("out.json",),
        staged_moves=[(job_dir / "out.json", view_dir / "out.json")],
        cancelled=False,
        stage_timer=None,
    )

    assert finished is True
    entries = _entries(case)
    assert len(entries) == 1
    with case.job_db.read() as conn:
        authority = conn.execute(
            "select storage_key, content_hash from job_artifacts where job_id=%s",
            (case.job_id,),
        ).fetchone()
        ref = conn.execute(
            "select storage_key from node_memo_object_refs where entry_id=%s",
            (entries[0]["id"],),
        ).fetchone()
    assert authority["content_hash"] == hashlib.sha256(payload).hexdigest()
    assert ref["storage_key"] == authority["storage_key"]


def test_worker_validator_failure_never_stores_even_with_authority_ready(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _case(job_db, tmp_path)
    payload = b'{"valid":false}\n'
    _authority(case, payload=payload)
    handler = AgentCompletionHandler(
        case.repo,
        _ArtifactRefs(),
        tmp_path / "jobs",
        tmp_path / "bundles",
        skill_manager=object(),
        object_store=JobArtifactObjectStore(case.job_db.dsn_identity, FakeObjectStorage()),
    )
    monkeypatch.setattr(
        "server.app.agent_control.completion_staged.validate_worker_outputs",
        lambda *args, **kwargs: "validator rejected output",
    )
    job = case.job_db.get_job(case.job_id)
    assert job is not None
    job_dir = tmp_path / "jobs" / case.workspace_id / case.job_id
    view_dir = tmp_path / "staging"
    view_dir.mkdir(parents=True)
    (view_dir / "out.json").write_bytes(payload)
    job_dir.mkdir(parents=True, exist_ok=True)

    finished = completion_staged.finish_staged(
        handler,
        lease_id=case.claimed.lease_id,
        worker_id="worker",
        job_id=case.job_id,
        node_key=case.node.key,
        job=job,
        manifest={
            "kind": "code",
            "execution_id": case.claimed.execution_id,
            "expected_outputs": ["out.json"],
        },
        outcome=AgentOutcome(
            status="completed",
            exit_code=0,
            output_artifacts={"out.json": "sha256:" + hashlib.sha256(payload).hexdigest()},
        ),
        job_dir=job_dir,
        view_dir=view_dir,
        expected=("out.json",),
        staged_moves=[(job_dir / "out.json", view_dir / "out.json")],
        cancelled=False,
        stage_timer=None,
    )

    assert finished is True
    assert _counts(case) == (0, 0)
    with case.job_db.read() as conn:
        assert conn.execute("select status from job_nodes").fetchone()["status"] == "failed"


@pytest.mark.parametrize("failure_mode", ["node_failed", "store_error"])
def test_finish_many_mixed_outcomes_preserve_each_items_transaction_semantics(
    job_db: JobQueries, tmp_path: Path, failure_mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _case(job_db, tmp_path)
    second = _case(job_db, tmp_path)
    _authority(first)
    _authority(second)
    if failure_mode == "store_error":
        original = NodeMemoQueriesMixin.create_node_memo_entry_tx

        def fail_first_after_insert(conn, **kwargs):
            entry = original(conn, **kwargs)
            if kwargs["source_job_id"] == first.job_id:
                raise RuntimeError("injected first memo store failure")
            return entry

        monkeypatch.setattr(
            NodeMemoQueriesMixin, "create_node_memo_entry_tx", fail_first_after_insert
        )
    first_result = _result(first, "failed" if failure_mode == "node_failed" else "completed")
    outcomes, _ = finish_many(
        first.repo,
        [
            (first.claimed.lease_id, first_result, None),
            (second.claimed.lease_id, _result(second), None),
        ],
    )

    assert outcomes == [True, True]
    assert _counts(first) == (0, 0)
    assert _counts(second) == (1, 1)
    with first.job_db.read() as conn:
        statuses = {
            row["job_id"]: row["status"]
            for row in conn.execute(
                "select job_id, status from job_nodes where job_id=any(%s)",
                ([first.job_id, second.job_id],),
            ).fetchall()
        }
    assert statuses == {
        first.job_id: "failed" if failure_mode == "node_failed" else "completed",
        second.job_id: "completed",
    }
