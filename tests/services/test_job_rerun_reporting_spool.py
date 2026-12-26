"""Strict reporting-spool ownership revocation for explicit rerun (#1695 Build C)."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from server.app.agent_broker import AgentExecutionBroker, AgentExecutionRequest
from server.app.agent_broker.heartbeat_batch import batch_heartbeat
from server.app.agent_broker.remote_artifact_refresh import refresh_artifact_uploads
from server.app.agent_broker.reporting_spool import read_reporting_lease_states
from server.app.agent_control.registry import AgentWorkerRegistry
from server.app.db.transaction import write_transaction
from server.app.executors._lease_lifecycle import finish_lease
from server.app.executors._lease_write_gate import lease_artifact_write_current
from server.app.executors.leases import ExecutorLeaseRepository
from server.app.executors.models import ExecutionResult
from server.app.services.job_artifact_mutation import JobArtifactMutationService
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.job_operation_error import JobOperationError
from server.app.services.job_pause import JobPauseService
from server.app.services.job_rerun import JobRerunService
from server.app.services.job_rerun.preview import batch_rerun_preview
from server.app.services.run_batch import cancel_run_batch
from tests.fakes.storage import FakeObjectStorage
from tests.helpers import publish_builtin_revision


@dataclass
class ReportingFixture:
    job: dict[str, Any]
    broker: AgentExecutionBroker
    service: JobRerunService
    execution_id: str
    lease_id: str
    run_id: str


def _reporting_fixture(job_db, settings, *, node_key: str = "write_script") -> ReportingFixture:
    workspace = job_db.create_workspace("spool-rerun")
    publish_builtin_revision(job_db, workspace["id"])
    batch = job_db.create_run(
        "education_video_problems_generation",
        "batch_by_ids",
        {"question_ids": ["Q1"]},
        workspace_id=workspace["id"],
    )
    job = job_db.create_job(
        workflow_key="education_video_problems_generation",
        source_type="question",
        source_id="Q1",
        run_id=batch["id"],
        title="Question 1",
        node_keys=["write_script", "review_script", "generate_questions"],
        workspace_id=workspace["id"],
    )
    AgentWorkerRegistry(job_db.dsn_identity).issue_token(
        worker_id="worker-spool",
        name="worker-spool",
        runtimes=["pi"],
        models=[{"provider": "gateway", "model": "test-model", "runtime": "pi"}],
        max_concurrency=4,
        protocol_version=10,
    )
    broker = AgentExecutionBroker(job_db.dsn_identity, data_dir=settings.data_dir)
    execution_id = f"exec-{node_key}"
    generation = int(job["execution_generation"])
    assert broker.enqueue(
        AgentExecutionRequest(
            workspace_id=workspace["id"],
            job_id=job["id"],
            workflow_key=workspace["id"],
            node_key=node_key,
            agent_id=node_key,
            agent_definition_hash="self-contained",
            execution_id=execution_id,
            execution_generation=generation,
            profile_source="node",
            runtime="pi",
            manifest={
                "job_id": job["id"],
                "workspace_id": workspace["id"],
                "execution_id": execution_id,
                "expected_outputs": ["nested/out.json"],
                "execution": {
                    "runtime": "pi",
                    "provider": "gateway",
                    "model": "test-model",
                    "timeout_seconds": 60,
                },
            },
        )
    )
    claim = broker.claim("worker-spool")
    assert claim is not None and claim.execution_id == execution_id
    assert broker.release_slot(execution_id, "worker-spool", claim.lease_id)
    service = JobRerunService(
        job_db,
        ExecutorLeaseRepository(job_db, data_dir=settings.data_dir),
        settings,
        JobArtifactMutationService(settings.jobs_dir),
        object_store=JobArtifactObjectStore(job_db.dsn_identity, FakeObjectStorage()),
    )
    with job_db.connect() as conn:
        request = conn.execute(
            "select node_run_id from agent_execution_requests where execution_id=%s",
            (execution_id,),
        ).fetchone()
    return ReportingFixture(
        job=job,
        broker=broker,
        service=service,
        execution_id=execution_id,
        lease_id=claim.lease_id,
        run_id=str(request["node_run_id"]),
    )


def _request(job_db, execution_id: str) -> dict[str, Any]:
    with job_db._connect_read() as conn:
        row = conn.execute(
            "select state, lease_id, execution_generation from agent_execution_requests"
            " where execution_id=%s",
            (execution_id,),
        ).fetchone()
    assert row is not None
    return dict(row)


def test_rerun_revokes_reporting_spool_and_fences_late_writes(job_db, settings) -> None:
    fixture = _reporting_fixture(job_db, settings)
    store = fixture.service.object_store
    assert refresh_artifact_uploads(
        fixture.broker,
        store,
        execution_id=fixture.execution_id,
        worker_id="worker-spool",
        lease_id=fixture.lease_id,
        worker_protocol_version=10,
    )
    with write_transaction(job_db.dsn_identity) as conn:
        assert lease_artifact_write_current(conn, fixture.lease_id, fixture.job["id"])

    result = fixture.service.rerun(fixture.job["workspace_id"], fixture.job["id"], "write_script")

    assert result["status"] == "succeeded"
    assert _request(job_db, fixture.execution_id)["state"] == "cancelled"
    with job_db._connect_read() as conn:
        lease = conn.execute(
            "select status from executor_leases where id=%s", (fixture.lease_id,)
        ).fetchone()
        run = conn.execute("select status from node_runs where id=%s", (fixture.run_id,)).fetchone()
    assert lease["status"] == "released"
    assert run["status"] == "cancelled"
    job = job_db.get_job(fixture.job["id"])
    assert int(job["execution_generation"]) == int(fixture.job["execution_generation"]) + 1
    assert job_db.get_job_node(fixture.job["id"], "write_script")["status"] == "pending"
    assert not fixture.broker.heartbeat(fixture.execution_id, "worker-spool", fixture.lease_id)
    verdict = batch_heartbeat(
        fixture.broker,
        "worker-spool",
        [{"execution_id": fixture.execution_id, "lease_id": fixture.lease_id}],
    )
    assert verdict["lost"] == [fixture.execution_id]
    assert verdict["settled"] == []
    assert (
        refresh_artifact_uploads(
            fixture.broker,
            store,
            execution_id=fixture.execution_id,
            worker_id="worker-spool",
            lease_id=fixture.lease_id,
            worker_protocol_version=10,
        )
        is None
    )
    with write_transaction(job_db.dsn_identity) as conn:
        assert not lease_artifact_write_current(conn, fixture.lease_id, fixture.job["id"])
        verdict = finish_lease(conn, fixture.lease_id, ExecutionResult("completed", 0))
    assert not verdict.applied
    assert (
        fixture.broker.mark_done(
            fixture.execution_id, "worker-spool", fixture.lease_id, {"status": "completed"}
        )
        is None
    )
    assert job_db.get_job_node(fixture.job["id"], "write_script")["status"] == "pending"


def test_expired_reporting_spool_is_revoked_and_new_attempt_can_enqueue(job_db, settings) -> None:
    fixture = _reporting_fixture(job_db, settings)
    with job_db.connect() as conn:
        conn.execute(
            "update executor_leases set expires_at=%s where id=%s",
            (datetime.now(UTC) - timedelta(seconds=1), fixture.lease_id),
        )

    result = fixture.service.rerun(fixture.job["workspace_id"], fixture.job["id"], "write_script")

    assert result["status"] == "succeeded"
    current = job_db.get_job(fixture.job["id"])
    execution_id = fixture.broker.enqueue(
        AgentExecutionRequest(
            workspace_id=current["workspace_id"],
            job_id=current["id"],
            workflow_key=current["workspace_id"],
            node_key="write_script",
            agent_id="write_script",
            agent_definition_hash="self-contained",
            execution_generation=int(current["execution_generation"]),
            profile_source="node",
            runtime="pi",
            manifest={
                "job_id": current["id"],
                "workspace_id": current["workspace_id"],
                "execution": {"provider": "gateway", "model": "test-model"},
            },
        )
    )
    assert execution_id is not None and execution_id != fixture.execution_id


def test_claimed_execution_and_out_of_scope_reporting_remain_busy(job_db, settings) -> None:
    fixture = _reporting_fixture(job_db, settings)
    with job_db.connect() as conn:
        conn.execute(
            "update agent_execution_requests set state='claimed' where execution_id=%s",
            (fixture.execution_id,),
        )
    with pytest.raises(JobOperationError) as claimed:
        fixture.service.rerun(fixture.job["workspace_id"], fixture.job["id"], "write_script")
    assert getattr(claimed.value, "reason_code", None) == "busy"
    assert _request(job_db, fixture.execution_id)["state"] == "claimed"

    with job_db.connect() as conn:
        conn.execute(
            "update agent_execution_requests set state='reporting', node_key='generate_questions'"
            " where execution_id=%s",
            (fixture.execution_id,),
        )
        conn.execute(
            "update executor_leases set node_key='generate_questions' where id=%s",
            (fixture.lease_id,),
        )
    with pytest.raises(JobOperationError) as outside:
        fixture.service.rerun(fixture.job["workspace_id"], fixture.job["id"], "write_script")
    assert getattr(outside.value, "reason_code", None) == "busy"
    assert _request(job_db, fixture.execution_id)["state"] == "reporting"


def test_pause_and_run_batch_cancel_do_not_revoke_reporting_spool(job_db, settings) -> None:
    fixture = _reporting_fixture(job_db, settings)
    with job_db.connect() as conn:
        conn.execute(
            "update agent_execution_requests set kind='code' where execution_id=%s",
            (fixture.execution_id,),
        )

    job_db.create_run_batch(
        fixture.job["run_id"],
        fixture.job["workspace_id"],
        {"question_ids": ["Q1"]},
        1,
        "test",
    )
    paused = JobPauseService(job_db).pause(fixture.job["workspace_id"], fixture.job["id"], "hold")
    _, batch = cancel_run_batch(job_db, fixture.job["workspace_id"], fixture.job["run_id"])

    assert paused["status"] == "succeeded"
    assert batch["status"] == "cancelled"
    assert _request(job_db, fixture.execution_id)["state"] == "reporting"
    assert fixture.broker.heartbeat(fixture.execution_id, "worker-spool", fixture.lease_id)
    assert fixture.broker.cancelled_code_executions("worker-spool") == []


def test_finish_and_rerun_converge_without_old_generation_completion(job_db, settings) -> None:
    fixture = _reporting_fixture(job_db, settings)
    with write_transaction(job_db.dsn_identity) as conn:
        conn.execute(
            "select pg_advisory_xact_lock(hashtext(%s))", (f"job-mutation:{fixture.job['id']}",)
        )
        outcome: dict[str, Any] = {}

        def finish_old() -> None:
            try:
                with write_transaction(job_db.dsn_identity) as finish_conn:
                    verdict = finish_lease(
                        finish_conn, fixture.lease_id, ExecutionResult("completed", 0)
                    )
                outcome["finish"] = verdict.applied
                outcome["done"] = fixture.broker.mark_done(
                    fixture.execution_id,
                    "worker-spool",
                    fixture.lease_id,
                    {"status": "completed"},
                )
            except Exception as exc:
                outcome["error"] = exc

        def rerun_new() -> None:
            try:
                outcome["rerun"] = fixture.service.rerun(
                    fixture.job["workspace_id"], fixture.job["id"], "write_script"
                )
            except Exception as exc:
                outcome["rerun_error"] = exc

        thread = threading.Thread(target=finish_old)
        rerun_thread = threading.Thread(target=rerun_new)
        thread.start()
        rerun_thread.start()
    thread.join(timeout=30)
    rerun_thread.join(timeout=30)

    assert not thread.is_alive() and not rerun_thread.is_alive()
    assert outcome.get("error") is None
    assert outcome.get("rerun_error") is None
    assert outcome["rerun"]["status"] == "succeeded"
    job = job_db.get_job(fixture.job["id"])
    assert int(job["execution_generation"]) == int(fixture.job["execution_generation"]) + 1
    assert job_db.get_job_node(fixture.job["id"], "write_script")["status"] == "pending"
    assert _request(job_db, fixture.execution_id)["state"] in {"done", "cancelled"}
    assert fixture.broker.heartbeat(fixture.execution_id, "worker-spool", fixture.lease_id) is False


def test_expired_sweeper_and_rerun_share_job_lock_without_ab_ba(job_db, settings) -> None:
    fixture = _reporting_fixture(job_db, settings)
    fixture.broker.lease_ttl_seconds = 1
    with job_db.connect() as conn:
        stale = datetime.now(UTC) - timedelta(minutes=10)
        conn.execute(
            "update agent_execution_requests set heartbeat_at=%s where execution_id=%s",
            (stale, fixture.execution_id),
        )
        conn.execute(
            "update agent_workers set last_seen_at=%s where worker_id='worker-spool'",
            (stale,),
        )
    outcome: dict[str, Any] = {}
    with write_transaction(job_db.dsn_identity) as conn:
        conn.execute(
            "select pg_advisory_xact_lock(hashtext(%s))",
            (f"job-mutation:{fixture.job['id']}",),
        )

        def sweep() -> None:
            try:
                outcome["sweep"] = fixture.broker.sweep_expired_claims()
            except Exception as exc:
                outcome["sweep_error"] = exc

        def rerun() -> None:
            try:
                outcome["rerun"] = fixture.service.rerun(
                    fixture.job["workspace_id"], fixture.job["id"], "write_script"
                )
            except Exception as exc:
                outcome["rerun_error"] = exc

        sweeper = threading.Thread(target=sweep)
        rerunner = threading.Thread(target=rerun)
        sweeper.start()
        rerunner.start()
    sweeper.join(timeout=30)
    rerunner.join(timeout=30)

    assert not sweeper.is_alive() and not rerunner.is_alive()
    assert outcome.get("sweep_error") is None
    assert outcome.get("rerun_error") is None
    assert outcome["rerun"]["status"] == "succeeded"
    assert _request(job_db, fixture.execution_id)["state"] == "cancelled"
    assert job_db.get_job_node(fixture.job["id"], "write_script")["status"] == "pending"
    assert not fixture.broker.heartbeat(fixture.execution_id, "worker-spool", fixture.lease_id)


def test_post_revocation_failure_rolls_back_entire_rerun(job_db, settings, monkeypatch) -> None:
    fixture = _reporting_fixture(job_db, settings)

    def fail_staging(*args: object, **kwargs: object) -> None:
        raise RuntimeError("injected staging failure")

    monkeypatch.setattr(fixture.service.artifact_service, "stage_outputs", fail_staging)
    with pytest.raises(JobOperationError) as outcome:
        fixture.service.rerun(fixture.job["workspace_id"], fixture.job["id"], "write_script")

    assert outcome.value.reason_code == "rerun_failed"
    assert _request(job_db, fixture.execution_id)["state"] == "reporting"
    with job_db._connect_read() as conn:
        lease = conn.execute(
            "select status from executor_leases where id=%s", (fixture.lease_id,)
        ).fetchone()
        run = conn.execute("select status from node_runs where id=%s", (fixture.run_id,)).fetchone()
    assert lease["status"] == "active"
    assert run["status"] == "running"
    assert int(job_db.get_job(fixture.job["id"])["execution_generation"]) == int(
        fixture.job["execution_generation"]
    )
    assert fixture.broker.heartbeat(fixture.execution_id, "worker-spool", fixture.lease_id)


def test_batch_preview_and_commit_share_spool_eligibility(job_db, settings) -> None:
    fixture = _reporting_fixture(job_db, settings)

    preview = batch_rerun_preview(
        fixture.service,
        fixture.job["workspace_id"],
        [fixture.job["id"]],
        "write_script",
    )
    result = fixture.service.batch_rerun(
        fixture.job["workspace_id"], [fixture.job["id"]], "write_script"
    )

    assert preview["eligible_count"] == 1
    assert preview["plans"][0]["planned_targets"] == ["write_script"]
    assert [item["status"] for item in result] == ["succeeded"]
    assert _request(job_db, fixture.execution_id)["state"] == "cancelled"


def test_repeated_explicit_rerun_never_resurrects_revoked_spool(job_db, settings) -> None:
    fixture = _reporting_fixture(job_db, settings)

    first = fixture.service.rerun(fixture.job["workspace_id"], fixture.job["id"], "write_script")
    second = fixture.service.rerun(fixture.job["workspace_id"], fixture.job["id"], "write_script")

    assert first["status"] == second["status"] == "succeeded"
    assert _request(job_db, fixture.execution_id)["state"] == "cancelled"
    with job_db._connect_read() as conn:
        lease = conn.execute(
            "select status from executor_leases where id=%s", (fixture.lease_id,)
        ).fetchone()
        run = conn.execute("select status from node_runs where id=%s", (fixture.run_id,)).fetchone()
    assert lease["status"] == "released"
    assert run["status"] == "cancelled"
    assert (
        int(job_db.get_job(fixture.job["id"])["execution_generation"])
        == int(fixture.job["execution_generation"]) + 2
    )
    assert not fixture.broker.heartbeat(fixture.execution_id, "worker-spool", fixture.lease_id)
    with write_transaction(job_db.dsn_identity) as conn:
        verdict = finish_lease(conn, fixture.lease_id, ExecutionResult("completed", 0))
    assert not verdict.applied


@pytest.mark.parametrize("expires_seconds", [300, -1], ids=["unexpired", "expired"])
def test_node_run_identity_drift_is_busy_with_full_rollback(
    job_db, settings, expires_seconds: int
) -> None:
    fixture = _reporting_fixture(job_db, settings)
    with job_db.connect() as conn:
        other_run = conn.execute(
            "insert into node_runs(job_id, node_key, status, execution_generation)"
            " values (%s, 'write_script', 'running', %s) returning id",
            (fixture.job["id"], fixture.job["execution_generation"]),
        ).fetchone()
        conn.execute(
            "update agent_execution_requests set node_run_id=%s where execution_id=%s",
            (other_run["id"], fixture.execution_id),
        )
        if expires_seconds < 0:
            stale = datetime.now(UTC) - timedelta(minutes=10)
            conn.execute(
                "update executor_leases set expires_at=%s where id=%s",
                (stale, fixture.lease_id),
            )
            conn.execute(
                "update agent_execution_requests set heartbeat_at=%s where execution_id=%s",
                (stale, fixture.execution_id),
            )
            conn.execute(
                "update agent_workers set last_seen_at=%s where worker_id='worker-spool'",
                (stale,),
            )
        conn.execute(
            "update agent_execution_requests set state='claimed' where execution_id=%s",
            (fixture.execution_id,),
        )

    assert not fixture.broker.release_slot(fixture.execution_id, "worker-spool", fixture.lease_id)
    with job_db.connect() as conn:
        conn.execute(
            "update agent_execution_requests set state='reporting' where execution_id=%s",
            (fixture.execution_id,),
        )

    with job_db._connect_read() as conn:
        states = read_reporting_lease_states(conn, [fixture.job["id"]], datetime.now(UTC))
    assert len(states) == 1
    assert states[0].reporting_active
    assert not states[0].reporting_owned
    assert fixture.broker.claimed_payload(fixture.execution_id, "worker-spool") is None
    assert (
        fixture.broker.mark_done(
            fixture.execution_id, "worker-spool", fixture.lease_id, {"status": "completed"}
        )
        is None
    )
    assert (
        refresh_artifact_uploads(
            fixture.broker,
            fixture.service.object_store,
            execution_id=fixture.execution_id,
            worker_id="worker-spool",
            lease_id=fixture.lease_id,
            worker_protocol_version=10,
        )
        is None
    )
    verdict = batch_heartbeat(
        fixture.broker,
        "worker-spool",
        [{"execution_id": fixture.execution_id, "lease_id": fixture.lease_id}],
    )
    assert verdict["lost"] == [fixture.execution_id]
    if expires_seconds < 0:
        assert fixture.broker.sweep_expired_claims() == []

    with pytest.raises(JobOperationError) as outcome:
        fixture.service.rerun(fixture.job["workspace_id"], fixture.job["id"], "write_script")

    assert outcome.value.reason_code == "busy"
    request = _request(job_db, fixture.execution_id)
    assert request["state"] == "reporting"
    with job_db._connect_read() as conn:
        lease = conn.execute(
            "select status, node_run_id from executor_leases where id=%s",
            (fixture.lease_id,),
        ).fetchone()
        runs = conn.execute(
            "select id, status from node_runs where id in (%s, %s)",
            (fixture.run_id, other_run["id"]),
        ).fetchall()
        request_run_id = conn.execute(
            "select node_run_id from agent_execution_requests where execution_id=%s",
            (fixture.execution_id,),
        ).fetchone()
    assert lease["status"] == "active"
    assert int(lease["node_run_id"]) == int(fixture.run_id)
    assert int(request_run_id["node_run_id"]) == int(other_run["id"])
    assert {int(run["id"]): run["status"] for run in runs} == {
        int(fixture.run_id): "running",
        int(other_run["id"]): "running",
    }
    assert int(job_db.get_job(fixture.job["id"])["execution_generation"]) == int(
        fixture.job["execution_generation"]
    )
    assert job_db.get_job_node(fixture.job["id"], "write_script")["status"] == "running"


@pytest.mark.parametrize("drift_field", ["execution_id", "job_id", "node_key"])
def test_expired_request_identity_drift_is_found_and_busy_with_full_rollback(
    job_db, settings, drift_field: str
) -> None:
    fixture = _reporting_fixture(job_db, settings)
    drift_value = {
        "execution_id": "exec-drift",
        "job_id": "job-drift",
        "node_key": "review_script",
    }[drift_field]
    unrelated_job = None
    if drift_field == "job_id":
        unrelated_job = job_db.create_job(
            workflow_key="education_video_problems_generation",
            source_type="question",
            source_id="Q2",
            run_id=fixture.job["run_id"],
            title="Unrelated job",
            node_keys=["write_script"],
            workspace_id=fixture.job["workspace_id"],
        )
        drift_value = str(unrelated_job["id"])
    stale = datetime.now(UTC) - timedelta(minutes=10)
    with job_db.connect() as conn:
        conn.execute(
            "update executor_leases set expires_at=%s where id=%s",
            (stale, fixture.lease_id),
        )
        conn.execute(
            "update agent_execution_requests set heartbeat_at=%s where execution_id=%s",
            (stale, fixture.execution_id),
        )
        conn.execute(
            "update agent_workers set last_seen_at=%s where worker_id='worker-spool'",
            (stale,),
        )
        conn.execute(
            f"update agent_execution_requests set {drift_field}=%s where execution_id=%s",
            (drift_value, fixture.execution_id),
        )
    job_db.update_job_node(fixture.job["id"], "write_script", status="completed")

    preview = batch_rerun_preview(
        fixture.service,
        fixture.job["workspace_id"],
        [fixture.job["id"]],
        "write_script",
    )
    with pytest.raises(JobOperationError) as outcome:
        fixture.service.rerun(fixture.job["workspace_id"], fixture.job["id"], "write_script")
    with job_db._connect_read() as conn:
        states = read_reporting_lease_states(conn, [fixture.job["id"]], datetime.now(UTC))

    assert preview["eligible_count"] == 0
    assert preview["plans"][0]["planned_targets"] == []
    assert outcome.value.reason_code == "busy"
    assert len(states) == 1
    assert states[0].reporting_active
    assert not states[0].reporting_owned
    with job_db._connect_read() as conn:
        request = conn.execute(
            "select execution_id, job_id, node_key, state from agent_execution_requests"
            " where lease_id=%s",
            (fixture.lease_id,),
        ).fetchone()
        lease = conn.execute(
            "select status from executor_leases where id=%s", (fixture.lease_id,)
        ).fetchone()
        run = conn.execute("select status from node_runs where id=%s", (fixture.run_id,)).fetchone()
    assert request["state"] == "reporting"
    assert request[drift_field] == drift_value
    assert lease["status"] == "active"
    assert run["status"] == "running"
    assert int(job_db.get_job(fixture.job["id"])["execution_generation"]) == int(
        fixture.job["execution_generation"]
    )
    assert job_db.get_job_node(fixture.job["id"], "write_script")["status"] == "completed"
    if unrelated_job is not None:
        assert int(job_db.get_job(unrelated_job["id"])["execution_generation"]) == 0
