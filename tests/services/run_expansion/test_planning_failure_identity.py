from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from botocore.exceptions import ClientError

from server.app.jobs.queries.run_expansion_batches import RunExpansionBatchQueries
from server.app.services.run_batch_feeder import RunBatchFeeder
from tests.fakes.storage import FakeObjectStorage
from tests.services.run_expansion.helpers import (
    expansion_service,
    manifest_item,
    publish_expansion_workflow,
    seed_share,
    upload_planning_artifact,
)


def _accept(job_db, settings, storage, workspace_id: str):
    receipt, jobs = seed_share(
        job_db,
        settings,
        storage,
        source_workspace_id=f"{workspace_id}-source",
        target_workspace_id=workspace_id,
    )
    publish_expansion_workflow(job_db, workspace_id)
    service = expansion_service(job_db, settings, storage)
    items = [manifest_item(receipt, jobs)]
    accepted = service.create_run_async(
        workspace_id,
        workflow_key=workspace_id,
        items=items,
        created_by="user:test",
    )
    return service, jobs, items, accepted


def _target_reached(job_db, job) -> None:
    job_db.pause_job(str(job["id"]), "target_reached")
    with job_db.write() as conn:
        conn.execute("update jobs set status='paused' where id=%s", (str(job["id"]),))


@pytest.mark.parametrize("failure_kind", ["success", "hash", "descriptor", "transient"])
def test_stale_planning_outcome_cannot_overwrite_reaccepted_attempt(
    job_db, settings, monkeypatch, failure_kind
) -> None:
    storage = FakeObjectStorage()
    service, jobs, items, accepted = _accept(job_db, settings, storage, "planning-stale-hash-race")
    run_id = str(accepted["run"]["id"])
    batch_a = job_db.get_run_batch(run_id)
    planning_a = job_db.get_job(str(batch_a["planning_job_id"]))
    stale_payload = (
        json.dumps(
            {
                "format": "agent-legion-run-items-v1",
                "items": [
                    {
                        "source_job_id": (
                            "outside-the-share"
                            if failure_kind == "descriptor"
                            else str(jobs[0]["id"])
                        ),
                        "params": {"variant": "stale-a"},
                    }
                ],
            }
        ).encode()
        if failure_kind in {"success", "descriptor"}
        else b"{}"
    )
    upload_planning_artifact(
        job_db,
        storage,
        planning_a,
        stale_payload,
        content_hash="0" * 64 if failure_kind == "hash" else None,
    )
    _target_reached(job_db, planning_a)
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)

    read_a_started = threading.Event()
    read_b_started = threading.Event()
    finish_stale_read = threading.Event()
    finish_current_read = threading.Event()
    original_open_stream = feeder.expansion.artifact_objects.open_stream

    def block_both_reads(row):
        if str(row["job_id"]) == str(planning_a["id"]):
            read_a_started.set()
            assert finish_stale_read.wait(timeout=10)
            if failure_kind == "transient":
                raise ClientError(
                    {"Error": {"Code": "503", "Message": "injected storage outage"}}, "GetObject"
                )
        else:
            read_b_started.set()
            assert finish_current_read.wait(timeout=10)
        return original_open_stream(row)

    monkeypatch.setattr(feeder.expansion.artifact_objects, "open_stream", block_both_reads)
    with ThreadPoolExecutor(max_workers=2) as pool:
        stale = pool.submit(feeder.consume_once)
        assert read_a_started.wait(timeout=10)
        assert job_db.get_run_batch(run_id)["status"] == "running"

        cancelled = service.cancel_run_batch("planning-stale-hash-race", run_id)
        assert cancelled["batch"]["status"] == "cancelled"
        reaccepted = service.create_run_async(
            "planning-stale-hash-race",
            workflow_key="planning-stale-hash-race",
            items=items,
            created_by="user:test",
        )
        assert reaccepted["run"]["id"] == run_id
        batch_b = job_db.get_run_batch(run_id)
        planning_b = job_db.get_job(str(batch_b["planning_job_id"]))
        assert batch_b["status"] == "planning"
        assert str(planning_b["id"]) != str(planning_a["id"])
        assert json.loads(str(batch_b["target_spec_json"]))["planning_attempt"] == 2

        descriptors = [{"source_job_id": str(jobs[0]["id"]), "params": {"variant": "healthy-b"}}]
        payload = json.dumps(
            {"format": "agent-legion-run-items-v1", "items": descriptors}, ensure_ascii=False
        ).encode()
        upload_planning_artifact(job_db, storage, planning_b, payload)
        _target_reached(job_db, planning_b)
        current_attempt = pool.submit(feeder.consume_once)
        assert read_b_started.wait(timeout=10)
        before_stale_failure = job_db.get_run_batch(run_id)
        run_before_stale_failure = job_db.get_run(run_id)
        assert before_stale_failure["status"] == "running"

        finish_stale_read.set()
        try:
            assert stale.result(timeout=20) is (failure_kind != "transient")
            current = job_db.get_run_batch(run_id)
            run = job_db.get_run(run_id)
            assert (current["status"], run["status"]) == ("running", "created")
            assert str(current["planning_job_id"]) == str(planning_b["id"])
            assert current["error_message"] == run["error_message"] == ""
            assert current["updated_at"] == before_stale_failure["updated_at"]
            assert run["updated_at"] == run_before_stale_failure["updated_at"]
            assert current["planning_not_before"] is None
            assert current["finished_at"] is None
            current_spec = json.loads(str(current["target_spec_json"]))
            assert current_spec["planning_attempt"] == 2
            assert current_spec["phase"] == "planning"
            assert "expanded_items" not in current_spec
        finally:
            finish_stale_read.set()
            finish_current_read.set()
        assert current_attempt.result(timeout=20) is True

    completed = job_db.get_run_batch(run_id)
    assert completed["status"] == "awaiting_confirmation"
    assert str(completed["planning_job_id"]) == str(planning_b["id"])
    completed_spec = json.loads(str(completed["target_spec_json"]))
    assert completed_spec["expanded_items"][0]["params"] == {"variant": "healthy-b"}
    assert job_db.get_run(run_id)["status"] == "created"


@pytest.mark.parametrize("assigned_during_claim", [False, True])
def test_same_attempt_failure_covers_job_assignment_boundary(
    job_db, settings, assigned_during_claim
) -> None:
    storage = FakeObjectStorage()
    workspace_id = (
        "planning-empty-job-assigned" if assigned_during_claim else "planning-empty-job-open"
    )
    service, _jobs, _items, accepted = _accept(job_db, settings, storage, workspace_id)
    run_id = str(accepted["run"]["id"])
    batch = job_db.get_run_batch(run_id)
    planning = job_db.get_job(str(batch["planning_job_id"]))
    payload = json.loads(str(batch["target_spec_json"]))
    if assigned_during_claim:
        upload_planning_artifact(job_db, storage, planning, b"{}", content_hash="0" * 64)
        _target_reached(job_db, planning)
    else:
        payload["items"] = []
    with job_db.write() as conn:
        conn.execute(
            "update run_batches set planning_job_id='', target_spec_json=%s where run_id=%s",
            (json.dumps(payload), run_id),
        )
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)

    assert feeder.consume_once() is True

    current = job_db.get_run_batch(run_id)
    run = job_db.get_run(run_id)
    assert (current["status"], run["status"]) == ("failed", "failed")
    assert current["planning_job_id"] == (str(planning["id"]) if assigned_during_claim else "")
    assert current["error_message"] == run["error_message"] != ""
    assert json.loads(str(current["target_spec_json"]))["planning_attempt"] == 1


def test_pause_wins_over_current_attempt_failure(job_db, settings, monkeypatch) -> None:
    storage = FakeObjectStorage()
    workspace_id = "planning-pause-hash-race"
    service, _jobs, _items, accepted = _accept(job_db, settings, storage, workspace_id)
    run_id = str(accepted["run"]["id"])
    batch = job_db.get_run_batch(run_id)
    planning = job_db.get_job(str(batch["planning_job_id"]))
    upload_planning_artifact(job_db, storage, planning, b"{}", content_hash="0" * 64)
    _target_reached(job_db, planning)
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    read_started = threading.Event()
    finish_read = threading.Event()
    original_open_stream = feeder.expansion.artifact_objects.open_stream

    def blocked_read(row):
        read_started.set()
        assert finish_read.wait(timeout=10)
        return original_open_stream(row)

    monkeypatch.setattr(feeder.expansion.artifact_objects, "open_stream", blocked_read)
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(feeder.consume_once)
        assert read_started.wait(timeout=10)
        paused = service.pause_run_batch(workspace_id, run_id)
        assert paused["batch"]["status"] == "paused"
        finish_read.set()
        assert attempt.result(timeout=20) is True

    current = job_db.get_run_batch(run_id)
    run = job_db.get_run(run_id)
    assert (current["status"], run["status"]) == ("paused", "created")
    assert current["error_message"] == run["error_message"] == ""
    assert current["finished_at"] is None


def test_run_sync_failure_rolls_back_planning_batch_failure(job_db, settings, monkeypatch) -> None:
    storage = FakeObjectStorage()
    workspace_id = "planning-failure-atomicity"
    service, _jobs, _items, accepted = _accept(job_db, settings, storage, workspace_id)
    run_id = str(accepted["run"]["id"])
    batch = job_db.get_run_batch(run_id)
    planning = job_db.get_job(str(batch["planning_job_id"]))
    upload_planning_artifact(job_db, storage, planning, b"{}", content_hash="0" * 64)
    _target_reached(job_db, planning)
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    original_write = job_db.write

    class FailRunSync:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, sql, params=()):
            if sql.lstrip().lower().startswith("update runs"):
                raise RuntimeError("injected run sync failure")
            return self.conn.execute(sql, params)

    @contextmanager
    def fail_run_sync():
        with original_write() as conn:
            yield FailRunSync(conn)

    monkeypatch.setattr(job_db, "write", fail_run_sync)
    with pytest.raises(RuntimeError, match="injected run sync failure"):
        feeder.consume_once()

    current = job_db.get_run_batch(run_id)
    run = job_db.get_run(run_id)
    assert (current["status"], run["status"]) == ("running", "created")
    assert current["error_message"] == run["error_message"] == ""
    assert current["finished_at"] is None


def test_non_planning_batch_failure_keeps_original_containment(job_db, settings) -> None:
    workspace_id = "plain-batch-failure"
    job_db.create_workspace(workspace_id)
    run = job_db.create_run(
        workspace_id,
        "items",
        {"failure": "plain"},
        workspace_id=workspace_id,
    )
    run_id = str(run["id"])
    job_db.create_run_batch(run_id, workspace_id, {}, 0, "user:test")
    with job_db.write() as conn:
        conn.execute("update run_batches set target_spec_json='{' where run_id=%s", (run_id,))
    feeder = RunBatchFeeder(job_db, settings)

    assert feeder.consume_once() is True

    current = job_db.get_run_batch(run_id)
    run = job_db.get_run(run_id)
    assert (current["status"], run["status"]) == ("failed", "failed")
    assert current["error_message"] == run["error_message"] != ""
    assert current["finished_at"] is not None


def test_post_planning_run_sync_cannot_regress_completed_run(job_db, settings, monkeypatch) -> None:
    storage = FakeObjectStorage()
    workspace_id = "planning-post-completion-sync"
    service, jobs, _items, accepted = _accept(job_db, settings, storage, workspace_id)
    run_id = str(accepted["run"]["id"])
    batch = job_db.get_run_batch(run_id)
    planning = job_db.get_job(str(batch["planning_job_id"]))
    payload = json.dumps(
        {
            "format": "agent-legion-run-items-v1",
            "items": [{"source_job_id": str(jobs[0]["id"])}],
        }
    ).encode()
    upload_planning_artifact(job_db, storage, planning, payload)
    _target_reached(job_db, planning)
    feeder_a = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    original_complete = feeder_a.expansion.batch_queries.complete_planning
    planning_completed = threading.Event()
    finish_stale_sync = threading.Event()

    def pause_after_complete(*args, **kwargs):
        updated = original_complete(*args, **kwargs)
        assert updated is not None
        planning_completed.set()
        assert finish_stale_sync.wait(timeout=10)
        return updated

    monkeypatch.setattr(feeder_a.expansion.batch_queries, "complete_planning", pause_after_complete)
    with ThreadPoolExecutor(max_workers=1) as pool:
        stale_sync = pool.submit(feeder_a.consume_once)
        try:
            assert planning_completed.wait(timeout=10)
            assert job_db.get_run_batch(run_id)["status"] == "awaiting_confirmation"
            resumed = service.resume_run_batch(workspace_id, run_id)
            assert resumed["batch"]["status"] == "pending"

            feeder_b = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
            while feeder_b.consume_once():
                pass
            assert job_db.get_run_batch(run_id)["status"] == "completed"
            assert job_db.get_run(run_id)["status"] == "completed"
        finally:
            finish_stale_sync.set()
        assert stale_sync.result(timeout=20) is True

    current = job_db.get_run_batch(run_id)
    run = job_db.get_run(run_id)
    assert (current["status"], run["status"]) == ("completed", "completed")
    assert run["created_count"] == 1


def test_stale_planning_job_assignment_cannot_replace_reaccepted_job(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    workspace_id = "planning-stale-assignment-race"
    service, jobs, items, accepted = _accept(job_db, settings, storage, workspace_id)
    run_id = str(accepted["run"]["id"])
    batch_a = job_db.get_run_batch(run_id)
    planning_a = job_db.get_job(str(batch_a["planning_job_id"]))
    payload = json.dumps(
        {
            "format": "agent-legion-run-items-v1",
            "items": [{"source_job_id": str(jobs[0]["id"]), "params": {"variant": "a"}}],
        }
    ).encode()
    upload_planning_artifact(job_db, storage, planning_a, payload)
    _target_reached(job_db, planning_a)
    with job_db.write() as conn:
        conn.execute("update run_batches set planning_job_id='' where run_id=%s", (run_id,))
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    original_set = RunExpansionBatchQueries.set_planning_job
    assignment_a_started = threading.Event()
    assignment_b_started = threading.Event()
    finish_assignment_a = threading.Event()
    finish_assignment_b = threading.Event()

    def control_assignments(self, claimed, job_id):
        thread_name = threading.current_thread().name
        if thread_name == "planning-a":
            assignment_a_started.set()
            assert finish_assignment_a.wait(timeout=10)
        elif thread_name == "planning-b":
            assignment_b_started.set()
            assert finish_assignment_b.wait(timeout=10)
        return original_set(self, claimed, job_id)

    def named_call(name, operation):
        threading.current_thread().name = name
        return operation()

    monkeypatch.setattr(RunExpansionBatchQueries, "set_planning_job", control_assignments)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            stale = pool.submit(named_call, "planning-a", feeder.consume_once)
            assert assignment_a_started.wait(timeout=10)
            cancelled = service.cancel_run_batch(workspace_id, run_id)
            assert cancelled["batch"]["status"] == "cancelled"
            reaccepting = pool.submit(
                named_call,
                "planning-b",
                lambda: service.create_run_async(
                    workspace_id,
                    workflow_key=workspace_id,
                    items=items,
                    created_by="user:test",
                ),
            )
            assert assignment_b_started.wait(timeout=10)
            batch_b = job_db.get_run_batch(run_id)
            assert batch_b["status"] == "planning"
            assert batch_b["planning_job_id"] == ""
            assert json.loads(str(batch_b["target_spec_json"]))["planning_attempt"] == 2

            finish_assignment_a.set()
            assert stale.result(timeout=20) is True
            finish_assignment_b.set()
            reaccepted = reaccepting.result(timeout=20)
            assert reaccepted["run"]["id"] == run_id
        finally:
            finish_assignment_a.set()
            finish_assignment_b.set()

    current = job_db.get_run_batch(run_id)
    run = job_db.get_run(run_id)
    planning_b = job_db.get_job(str(current["planning_job_id"]))
    assert (current["status"], run["status"]) == ("planning", "created")
    assert str(planning_b["id"]) != str(planning_a["id"])
    assert current["error_message"] == run["error_message"] == ""
    current_spec = json.loads(str(current["target_spec_json"]))
    assert current_spec["planning_attempt"] == 2
    assert current_spec["phase"] == "planning"

    upload_planning_artifact(job_db, storage, planning_b, payload)
    _target_reached(job_db, planning_b)
    assert feeder.consume_once() is True
    assert job_db.get_run_batch(run_id)["status"] == "awaiting_confirmation"
