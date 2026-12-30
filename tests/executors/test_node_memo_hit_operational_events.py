from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from server.app.executors.leases import ExecutorLeaseRepository
from server.app.jobs import JobQueries
from server.app.jobs.queries.job_node_memo_events import JobNodeMemoEventQueriesMixin
from server.app.jobs.queries.node_memo import NodeMemoQueriesMixin
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.job_rerun import JobRerunService
from server.app.workflow_worker import code_memo_claim
from server.app.workflow_worker.code_memo_claim import try_claim_code_memo_or_worker
from tests.executors.node_memo_hit_helpers import completed_case, real_request, target_case
from tests.executors.node_memo_store_helpers import _authority, _entries, _result
from tests.fakes.storage import FakeObjectStorage


@pytest.mark.parametrize("event_store_fails", [False, True])
def test_store_failure_event_is_separate_from_real_completion(
    job_db: JobQueries,
    tmp_path: Path,
    settings,
    monkeypatch: pytest.MonkeyPatch,
    event_store_fails: bool,
) -> None:
    storage = FakeObjectStorage()
    case = completed_case(job_db, tmp_path, storage)
    old_entry = _entries(case)[0]
    service = JobRerunService(
        job_db,
        ExecutorLeaseRepository(job_db, data_dir=settings.data_dir),
        settings,
        object_store=JobArtifactObjectStore(case.job_db, storage),
    )
    assert (
        service.rerun(case.workspace_id, case.job_id, case.node.key, force_recompute=True)["status"]
        == "succeeded"
    )
    claimed = case.repo.try_claim(real_request(case, generation=1))
    assert claimed is not None
    case.claimed = claimed
    row = _authority(case, payload=b'{"output":"new-authority"}\n')
    storage.objects[row["storage_key"]] = b'{"output":"new-authority"}\n'
    original = NodeMemoQueriesMixin.create_node_memo_entry_tx

    def fail_after_insert(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("injected forced store failure")

    monkeypatch.setattr(NodeMemoQueriesMixin, "create_node_memo_entry_tx", fail_after_insert)
    if event_store_fails:

        def fail_event(conn, event):
            raise TimeoutError("injected operational event failure")

        monkeypatch.setattr(
            JobNodeMemoEventQueriesMixin,
            "record_node_memo_event_tx",
            staticmethod(fail_event),
        )

    assert case.repo.finish(claimed.lease_id, _result(case)) is True

    assert job_db.get_job_node(case.job_id, case.node.key)["status"] == "completed"
    assert storage.objects[row["storage_key"]] == b'{"output":"new-authority"}\n'
    assert [entry["id"] for entry in _entries(case)] == [old_entry["id"]]
    events = job_db.list_latest_job_node_memo_events(case.job_id)
    if event_store_fails:
        assert events == []
    else:
        assert [event["event"] for event in events] == ["memo_cache_store_failed"]
        assert events[0]["node_run_id"] == claimed.node_run_id
        assert events[0]["node_execution_started"] is True
        assert events[0]["cache_write_attempted"] is True


@pytest.mark.parametrize("outcome", ["running", "completed"])
def test_force_missing_run_defer_is_superseded_by_same_generation_execution(
    job_db: JobQueries,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    worker = SimpleNamespace(job_db=job_db, code_dispatch=None)

    def force_dispatch() -> bool:
        job = job_db.get_job(target.job_id)
        assert job is not None
        return try_claim_code_memo_or_worker(
            worker,
            {"id": target.workspace_id, "node_config": {}},
            job,
            target.node,
            tmp_path / "jobs" / target.job_id,
            tmp_path / "logs" / "node.log",
            tuple(target.node.inputs),
            target.workspace_id,
            "code",
            None,
            None,
            None,
            execution_generation=0,
            force_recompute=True,
        )

    def execution_must_not_start(*args, **kwargs):
        raise AssertionError("missing run identity must defer before execution")

    monkeypatch.setattr(code_memo_claim, "try_claim_code_worker_node", execution_must_not_start)
    with job_db.write() as conn:
        conn.execute("update jobs set run_id='missing-run' where id=%s", (target.job_id,))

    assert force_dispatch() is True

    deferred = job_db.list_latest_job_node_memo_events(target.job_id)
    assert len(deferred) == 1
    assert deferred[0]["event"] == "memo_cache_defer"
    assert deferred[0]["reason"] == "run_identity_unavailable"
    assert deferred[0]["node_run_id"] is None
    assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "pending"
    with job_db.write() as conn:
        conn.execute(
            "insert into runs(id, workspace_id, source_kind) values ('ordinary-run', %s, 'test')",
            (target.workspace_id,),
        )
        conn.execute("update jobs set run_id='ordinary-run' where id=%s", (target.job_id,))
    claimed_runs = []

    def claim_real_forced_attempt(*args, **kwargs):
        claimed = target.repo.try_claim(real_request(target, generation=0))
        assert claimed is not None
        claimed_runs.append(claimed)
        return True

    monkeypatch.setattr(code_memo_claim, "try_claim_code_worker_node", claim_real_forced_attempt)
    assert force_dispatch() is True
    claimed = claimed_runs[0]
    current_run = job_db.get_node_run(target.job_id, claimed.node_run_id)
    assert current_run is not None
    assert current_run["execution_generation"] == deferred[0]["execution_generation"]
    assert current_run["started_at"] >= deferred[0]["last_seen_at"]
    assert current_run["status"] == "running"
    assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "running"
    assert job_db.list_latest_job_node_memo_events(target.job_id) == []

    if outcome == "completed":
        row = _authority(target, payload=b'{"output":"forced"}\n')
        storage.objects[row["storage_key"]] = b'{"output":"forced"}\n'
        assert target.repo.finish(claimed.lease_id, _result(target)) is True
        assert target.job_db.get_job_node(target.job_id, target.node.key)["status"] == "completed"
        assert job_db.list_latest_job_node_memo_events(target.job_id) == []

    with job_db.read() as conn:
        history = conn.execute(
            "select event from node_memo_events where job_id=%s", (target.job_id,)
        ).fetchall()
    assert [row["event"] for row in history] == ["memo_cache_defer"]
