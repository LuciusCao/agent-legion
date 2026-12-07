from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from server.app.jobs.queries.run_expansion_batches import RunExpansionBatchQueries
from server.app.services.job_errors import ConflictError
from server.app.services.run_batch_feeder import RunBatchFeeder
from tests.fakes.storage import FakeObjectStorage
from tests.services.run_expansion.helpers import (
    expansion_service,
    fail_expansion_node,
    manifest_item,
    publish_expansion_workflow,
    seed_share,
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
    return service, items, accepted


def _accept_named(service, workspace_id: str, items, thread_name: str):
    threading.current_thread().name = thread_name
    return service.create_run_async(
        workspace_id,
        workflow_key=workspace_id,
        items=items,
        created_by="user:test",
    )


def _fail_current_planning(job_db, settings, service, run_id: str):
    batch = job_db.get_run_batch(run_id)
    planning = job_db.get_job(str(batch["planning_job_id"]))
    fail_expansion_node(job_db, planning, "prepare", "injected deterministic planning failure")
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    assert feeder.consume_once() is True
    assert job_db.get_run_batch(run_id)["status"] == "failed"
    assert job_db.get_run(run_id)["status"] == "failed"
    assert job_db.get_job(str(planning["id"]))["status"] == "failed"
    return planning


def _attempt(batch) -> int:
    return int(json.loads(str(batch["target_spec_json"]))["planning_attempt"])


class _ResetRace:
    def __init__(self, monkeypatch) -> None:
        self.observed = {"reset-a": threading.Event(), "reset-b": threading.Event()}
        self.release = {"reset-a": threading.Event(), "reset-b": threading.Event()}
        original = RunExpansionBatchQueries.reset

        def control(queries, *args, **kwargs):
            name = threading.current_thread().name
            if name not in self.observed:
                return original(queries, *args, **kwargs)
            assert kwargs["target_spec"]["planning_attempt"] == 2
            self.observed[name].set()
            assert self.release[name].wait(timeout=20)
            return original(queries, *args, **kwargs)

        monkeypatch.setattr(RunExpansionBatchQueries, "reset", control)

    def wait_until_both_observed(self) -> None:
        for event in self.observed.values():
            assert event.wait(timeout=20)

    def release_all(self) -> None:
        for event in self.release.values():
            event.set()


def _planning_jobs(job_db, planning_run_id: str):
    with job_db.read() as conn:
        rows = conn.execute(
            "select * from jobs where run_id=%s order by id", (planning_run_id,)
        ).fetchall()
    return [dict(row) for row in rows]


def test_stale_reset_cannot_reuse_failed_job_from_same_next_attempt(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    workspace_id = "planning-reset-failed-job-race"
    service, items, accepted = _accept(job_db, settings, storage, workspace_id)
    run_id = str(accepted["run"]["id"])
    planning_run_id = str(job_db.get_run_batch(run_id)["planning_run_id"])
    planning_a = _fail_current_planning(job_db, settings, service, run_id)
    race = _ResetRace(monkeypatch)

    with ThreadPoolExecutor(max_workers=2) as pool:
        request_a = pool.submit(_accept_named, service, workspace_id, items, "reset-a")
        request_b = pool.submit(_accept_named, service, workspace_id, items, "reset-b")
        try:
            race.wait_until_both_observed()
            race.release["reset-a"].set()
            accepted_a = request_a.result(timeout=30)
            batch_a = job_db.get_run_batch(run_id)
            assert accepted_a["batch"]["status"] == "planning"
            assert _attempt(batch_a) == 2
            planning_b = job_db.get_job(str(batch_a["planning_job_id"]))
            assert str(planning_b["id"]) != str(planning_a["id"])

            blind_retry = service.create_run_async(
                workspace_id,
                workflow_key=workspace_id,
                items=items,
                created_by="user:test",
            )
            assert blind_retry["batch"]["status"] == "planning"
            assert str(job_db.get_run_batch(run_id)["planning_job_id"]) == str(planning_b["id"])
            assert _attempt(job_db.get_run_batch(run_id)) == 2

            _fail_current_planning(job_db, settings, service, run_id)
            before_batch = job_db.get_run_batch(run_id)
            before_run = job_db.get_run(run_id)
            before_jobs = _planning_jobs(job_db, planning_run_id)
            race.release["reset-b"].set()
            with pytest.raises(ConflictError, match="Planning reset is stale"):
                request_b.result(timeout=30)

            assert job_db.get_run_batch(run_id) == before_batch
            assert job_db.get_run(run_id) == before_run
            assert _planning_jobs(job_db, planning_run_id) == before_jobs
        finally:
            race.release_all()

    fresh_retry = service.create_run_async(
        workspace_id,
        workflow_key=workspace_id,
        items=items,
        created_by="user:test",
    )
    fresh_batch = job_db.get_run_batch(run_id)
    assert fresh_retry["batch"]["status"] == "planning"
    assert _attempt(fresh_batch) == 3
    assert str(fresh_batch["planning_job_id"]) not in {
        str(planning_a["id"]),
        str(planning_b["id"]),
    }
    assert job_db.get_job(str(fresh_batch["planning_job_id"]))["status"] != "failed"


def test_stale_reset_cannot_overwrite_a_higher_failed_attempt(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    workspace_id = "planning-reset-higher-attempt-race"
    service, items, accepted = _accept(job_db, settings, storage, workspace_id)
    run_id = str(accepted["run"]["id"])
    planning_run_id = str(job_db.get_run_batch(run_id)["planning_run_id"])
    _fail_current_planning(job_db, settings, service, run_id)
    race = _ResetRace(monkeypatch)

    with ThreadPoolExecutor(max_workers=2) as pool:
        request_a = pool.submit(_accept_named, service, workspace_id, items, "reset-a")
        request_b = pool.submit(_accept_named, service, workspace_id, items, "reset-b")
        try:
            race.wait_until_both_observed()
            race.release["reset-a"].set()
            request_a.result(timeout=30)
            batch_a = job_db.get_run_batch(run_id)
            assert _attempt(batch_a) == 2
            planning_b_id = str(batch_a["planning_job_id"])

            cancelled = service.cancel_run_batch(workspace_id, run_id)
            assert cancelled["batch"]["status"] == "cancelled"
            accepted_c = service.create_run_async(
                workspace_id,
                workflow_key=workspace_id,
                items=items,
                created_by="user:test",
            )
            assert accepted_c["batch"]["status"] == "planning"
            assert _attempt(job_db.get_run_batch(run_id)) == 3
            planning_c = _fail_current_planning(job_db, settings, service, run_id)
            assert str(planning_c["id"]) != planning_b_id
            before_batch = job_db.get_run_batch(run_id)
            before_run = job_db.get_run(run_id)
            before_jobs = _planning_jobs(job_db, planning_run_id)

            race.release["reset-b"].set()
            with pytest.raises(ConflictError, match="Planning reset is stale"):
                request_b.result(timeout=30)

            assert job_db.get_run_batch(run_id) == before_batch
            assert job_db.get_run(run_id) == before_run
            assert _planning_jobs(job_db, planning_run_id) == before_jobs
            assert _attempt(job_db.get_run_batch(run_id)) == 3
        finally:
            race.release_all()
