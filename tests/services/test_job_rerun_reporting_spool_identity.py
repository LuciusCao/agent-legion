"""Conservative candidacy for drifted reporting request/lease identities."""

from __future__ import annotations

from datetime import timedelta
from itertools import combinations, product
from typing import Any

import pytest

from server.app.agent_broker import AgentExecutionRequest
from server.app.agent_broker.reporting_spool import read_reporting_lease_states
from server.app.db.transaction import write_transaction
from server.app.executors._lease_lifecycle import finish_lease
from server.app.executors.models import ExecutionResult
from server.app.services.job_operation_error import JobOperationError
from server.app.services.job_rerun.preview import batch_rerun_preview
from tests.services.reporting_spool_fixture import reporting_fixture as _reporting_fixture

_DRIFT_FIELDS = (
    "execution_id",
    "job_id",
    "node_key",
    "lease_id",
    "node_run_id",
    "execution_generation",
)
_DRIFT_CASES = [
    *[(field,) for field in _DRIFT_FIELDS],
    *list(combinations(_DRIFT_FIELDS, 2)),
    ("lease_id", "execution_id", "node_run_id"),
    ("execution_id", "job_id", "lease_id", "node_run_id"),
    _DRIFT_FIELDS,
]
_TRUTH_CASES = list(
    product(
        ("queued", "claimed", "reporting", "done", "cancelled"),
        ("active", "released", "missing"),
        ("running", "settled"),
        ("exact", "drift", "missing"),
    )
)


def _enqueue_current(fixture) -> str | None:
    current = fixture.service.job_db.get_job(fixture.job["id"])
    return fixture.broker.enqueue(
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


def _inject_drift(
    fixture, fields: tuple[str, ...], *, empty_connections: bool = False
) -> tuple[str, Any]:
    job_db = fixture.service.job_db
    unrelated = None
    values: dict[str, Any] = {
        "execution_id": "" if empty_connections else "exec-drift",
        "node_key": "review_script",
        "lease_id": "" if empty_connections else "lease-drift",
        "execution_generation": int(fixture.job["execution_generation"]) + 1,
    }
    if "job_id" in fields:
        unrelated = job_db.create_job(
            workflow_key="education_video_problems_generation",
            source_type="question",
            source_id="Q-unrelated",
            run_id=fixture.job["run_id"],
            title="Unrelated job",
            node_keys=["write_script"],
            workspace_id=fixture.job["workspace_id"],
        )
        values["job_id"] = str(unrelated["id"])
    stale = fixture.service._now() - timedelta(minutes=10)
    with job_db.connect() as conn:
        if "node_run_id" in fields:
            other_run = conn.execute(
                "insert into node_runs(job_id, node_key, status, execution_generation)"
                " values (%s, 'write_script', 'running', %s) returning id",
                (fixture.job["id"], fixture.job["execution_generation"]),
            ).fetchone()
            values["node_run_id"] = int(other_run["id"])
        conn.execute(
            "update executor_leases set expires_at=%s where id=%s",
            (stale, fixture.lease_id),
        )
        assignments = ", ".join(f"{field}=%s" for field in fields)
        conn.execute(
            f"update agent_execution_requests set {assignments}, heartbeat_at=%s"
            " where execution_id=%s",
            (*[values[field] for field in fields], stale, fixture.execution_id),
        )
        conn.execute(
            "update agent_workers set last_seen_at=%s where worker_id='worker-spool'",
            (stale,),
        )
    job_db.update_job_node(fixture.job["id"], "write_script", status="completed")
    request_execution_id = (
        values["execution_id"] if "execution_id" in fields else fixture.execution_id
    )
    return str(request_execution_id), unrelated


def _snapshot(job_db, fixture, request_execution_id: str) -> dict[str, Any]:
    with job_db._connect_read() as conn:
        request = conn.execute(
            "select * from agent_execution_requests where execution_id=%s",
            (request_execution_id,),
        ).fetchone()
        lease = conn.execute(
            "select * from executor_leases where id=%s", (fixture.lease_id,)
        ).fetchone()
        runs = conn.execute(
            "select * from node_runs where job_id=%s order by id", (fixture.job["id"],)
        ).fetchall()
    return {
        "request": dict(request),
        "lease": dict(lease) if lease is not None else None,
        "runs": [dict(row) for row in runs],
    }


def _assert_busy_with_full_rollback(fixture, request_execution_id: str) -> None:
    job_db = fixture.service.job_db
    before = _snapshot(job_db, fixture, request_execution_id)

    preview = batch_rerun_preview(
        fixture.service,
        fixture.job["workspace_id"],
        [fixture.job["id"]],
        "write_script",
    )
    with pytest.raises(JobOperationError) as outcome:
        fixture.service.rerun(fixture.job["workspace_id"], fixture.job["id"], "write_script")

    assert preview["eligible_count"] == 0
    assert preview["plans"][0]["planned_targets"] == []
    assert outcome.value.reason_code == "busy"
    assert fixture.broker.sweep_expired_claims() == []
    assert _snapshot(job_db, fixture, request_execution_id) == before
    assert int(job_db.get_job(fixture.job["id"])["execution_generation"]) == int(
        fixture.job["execution_generation"]
    )
    assert job_db.get_job_node(fixture.job["id"], "write_script")["status"] == "completed"


@pytest.mark.parametrize("fields", _DRIFT_CASES, ids=lambda value: "+".join(value))
def test_expired_identity_drift_matrix_is_busy_with_full_rollback(
    job_db, settings, fields: tuple[str, ...]
) -> None:
    fixture = _reporting_fixture(job_db, settings)
    request_execution_id, unrelated = _inject_drift(fixture, fields)

    _assert_busy_with_full_rollback(fixture, request_execution_id)

    if unrelated is not None:
        assert int(job_db.get_job(unrelated["id"])["execution_generation"]) == 0


@pytest.mark.parametrize("field", ["lease_id", "node_run_id"])
def test_expired_legacy_null_identity_is_busy_with_full_rollback(
    job_db, settings, field: str
) -> None:
    fixture = _reporting_fixture(job_db, settings)
    stale = fixture.service._now() - timedelta(minutes=10)
    with job_db.connect() as conn:
        conn.execute(
            "update executor_leases set expires_at=%s where id=%s",
            (stale, fixture.lease_id),
        )
        conn.execute(
            f"update agent_execution_requests set {field}=null, heartbeat_at=%s"
            " where execution_id=%s",
            (stale, fixture.execution_id),
        )
        conn.execute(
            "update agent_workers set last_seen_at=%s where worker_id='worker-spool'",
            (stale,),
        )
    job_db.update_job_node(fixture.job["id"], "write_script", status="completed")

    _assert_busy_with_full_rollback(fixture, fixture.execution_id)


@pytest.mark.parametrize("empty_connections", [False, True], ids=["missing", "empty"])
def test_expired_dual_connection_drift_is_unmatched_and_conservatively_blocked(
    job_db, settings, empty_connections: bool
) -> None:
    fixture = _reporting_fixture(job_db, settings)
    request_execution_id, _ = _inject_drift(
        fixture, ("lease_id", "execution_id"), empty_connections=empty_connections
    )
    with job_db._connect_read() as conn:
        states = read_reporting_lease_states(conn, [fixture.job["id"]], fixture.service._now())

    assert len(states) == 1
    assert states[0].reporting_active
    assert states[0].reporting_unmatched
    assert not states[0].reporting_owned
    _assert_busy_with_full_rollback(fixture, request_execution_id)
    assert _enqueue_current(fixture) is None


def test_exact_reporting_owner_still_revokes_and_enqueue_recovers(job_db, settings) -> None:
    fixture = _reporting_fixture(job_db, settings)
    with job_db._connect_read() as conn:
        states = read_reporting_lease_states(conn, [fixture.job["id"]], fixture.service._now())
    assert len(states) == 1
    assert states[0].reporting_active
    assert not states[0].reporting_unmatched
    assert states[0].reporting_owned

    result = fixture.service.rerun(fixture.job["workspace_id"], fixture.job["id"], "write_script")

    assert result["status"] == "succeeded"
    assert _enqueue_current(fixture) is not None
    assert fixture.broker.sweep_expired_claims() == []


def test_legal_reporting_shards_remain_exact_and_revoke_together(job_db, settings) -> None:
    fixture = _reporting_fixture(job_db, settings)
    with job_db.connect() as conn:
        conn.execute(
            "update agent_execution_requests set manifest_json="
            " jsonb_set(manifest_json::jsonb, '{shard_index}', '0')::text"
            " where execution_id=%s",
            (fixture.execution_id,),
        )
        conn.executemany(
            "insert into node_shards(job_id, node_key, shard_index, status, input_json)"
            " values (%s, 'write_script', %s, 'pending', '{}')",
            [(fixture.job["id"], 0), (fixture.job["id"], 1)],
        )
        conn.execute(
            "update node_shards set status='running', execution_id=%s"
            " where job_id=%s and node_key='write_script' and shard_index=0",
            (fixture.execution_id, fixture.job["id"]),
        )
    shard_execution_id = fixture.broker.enqueue(
        AgentExecutionRequest(
            workspace_id=fixture.job["workspace_id"],
            job_id=fixture.job["id"],
            workflow_key=fixture.job["workspace_id"],
            node_key="write_script",
            agent_id="write_script",
            agent_definition_hash="self-contained",
            execution_id="exec-write-script-shard-1",
            execution_generation=int(fixture.job["execution_generation"]),
            profile_source="node",
            runtime="pi",
            manifest={
                "job_id": fixture.job["id"],
                "workspace_id": fixture.job["workspace_id"],
                "execution_id": "exec-write-script-shard-1",
                "shard_index": 1,
                "shard_input": {"q": 1},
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
    assert shard_execution_id is not None
    claim = fixture.broker.claim("worker-spool")
    assert claim is not None and claim.execution_id == shard_execution_id
    assert fixture.broker.release_slot(shard_execution_id, "worker-spool", claim.lease_id)
    with job_db._connect_read() as conn:
        states = read_reporting_lease_states(conn, [fixture.job["id"]], fixture.service._now())
    assert len(states) == 2
    assert all(state.reporting_owned and not state.reporting_unmatched for state in states)

    result = fixture.service.rerun(fixture.job["workspace_id"], fixture.job["id"], "write_script")

    assert result["status"] == "succeeded"
    with job_db._connect_read() as conn:
        requests = conn.execute(
            "select state from agent_execution_requests where job_id=%s order by execution_id",
            (fixture.job["id"],),
        ).fetchall()
        leases = conn.execute(
            "select status from executor_leases where job_id=%s order by id",
            (fixture.job["id"],),
        ).fetchall()
    assert {row["state"] for row in requests} == {"cancelled"}
    assert {row["status"] for row in leases} == {"released"}


def test_correctly_released_unrelated_rows_do_not_block_exact_rerun(job_db, settings) -> None:
    fixture = _reporting_fixture(job_db, settings)
    unrelated = _reporting_fixture(
        job_db,
        settings,
        node_key="review_script",
        workspace_name="spool-rerun-released",
        worker_id="worker-spool-released",
    )
    with job_db.connect() as conn:
        conn.execute(
            "update agent_execution_requests set state='cancelled',"
            " finished_at=current_timestamp where execution_id=%s",
            (unrelated.execution_id,),
        )
        conn.execute(
            "update executor_leases set status='released' where id=%s",
            (unrelated.lease_id,),
        )
        conn.execute(
            "update node_runs set status='cancelled', finished_at=current_timestamp where id=%s",
            (unrelated.run_id,),
        )

    with job_db._connect_read() as conn:
        states = read_reporting_lease_states(conn, [fixture.job["id"]], fixture.service._now())
    assert len(states) == 1 and states[0].reporting_owned
    result = fixture.service.rerun(fixture.job["workspace_id"], fixture.job["id"], "write_script")

    assert result["status"] == "succeeded"
    assert int(job_db.get_job(unrelated.job["id"])["execution_generation"]) == 0
    with job_db._connect_read() as conn:
        lease = conn.execute(
            "select status from executor_leases where id=%s", (unrelated.lease_id,)
        ).fetchone()
        request = conn.execute(
            "select state from agent_execution_requests where execution_id=%s",
            (unrelated.execution_id,),
        ).fetchone()
    assert lease["status"] == "released"
    assert request["state"] == "cancelled"


def test_settled_triple_connection_drift_is_busy_with_full_rollback(job_db, settings) -> None:
    fixture = _reporting_fixture(job_db, settings)
    stale = fixture.service._now() - timedelta(minutes=10)
    with job_db.connect() as conn:
        other_run = conn.execute(
            "insert into node_runs(job_id, node_key, status, execution_generation, finished_at)"
            " values (%s, 'write_script', 'completed', %s, current_timestamp) returning id",
            (fixture.job["id"], fixture.job["execution_generation"]),
        ).fetchone()
        conn.execute(
            "update node_runs set status='completed', finished_at=current_timestamp where id=%s",
            (fixture.run_id,),
        )
        conn.execute(
            "update executor_leases set expires_at=%s where id=%s",
            (stale, fixture.lease_id),
        )
        conn.execute(
            "update agent_execution_requests set heartbeat_at=%s, lease_id=%s,"
            " execution_id=%s, node_run_id=%s where execution_id=%s",
            (
                stale,
                "lease-drift",
                "exec-drift",
                other_run["id"],
                fixture.execution_id,
            ),
        )
        conn.execute(
            "update agent_workers set last_seen_at=%s where worker_id='worker-spool'",
            (stale,),
        )
    job_db.update_job_node(fixture.job["id"], "write_script", status="completed")
    with job_db._connect_read() as conn:
        states = read_reporting_lease_states(conn, [fixture.job["id"]], fixture.service._now())

    assert any(
        state.reporting_active and state.reporting_unmatched and not state.reporting_owned
        for state in states
    )
    _assert_busy_with_full_rollback(fixture, "exec-drift")
    assert _enqueue_current(fixture) is None
    with job_db._connect_read() as conn:
        request = conn.execute(
            "select state from agent_execution_requests where execution_id='exec-drift'"
        ).fetchone()
        lease = conn.execute(
            "select status from executor_leases where id=%s", (fixture.lease_id,)
        ).fetchone()
    assert request["state"] == "reporting"
    assert lease["status"] == "active"


def _prepare_truth_case(
    fixture,
    request_state: str,
    lease_state: str,
    run_state: str,
    association: str,
) -> tuple[str, dict[str, Any]]:
    job_db = fixture.service.job_db
    stale = fixture.service._now() - timedelta(minutes=10)
    normal_handoff = (
        request_state == "reporting"
        and lease_state == "released"
        and run_state == "settled"
        and association == "exact"
    )
    if normal_handoff:
        with write_transaction(job_db.dsn_identity) as conn:
            verdict = finish_lease(conn, fixture.lease_id, ExecutionResult("completed", 0))
        assert verdict.applied
    with job_db.connect() as conn:
        conn.execute(
            "update executor_leases set expires_at=%s where id=%s",
            (stale, fixture.lease_id),
        )
        if not normal_handoff:
            if lease_state == "released":
                conn.execute(
                    "update executor_leases set status='released' where id=%s",
                    (fixture.lease_id,),
                )
            elif lease_state == "missing":
                conn.execute("delete from executor_leases where id=%s", (fixture.lease_id,))
            if run_state == "settled":
                conn.execute(
                    "update node_runs set status='completed', finished_at=current_timestamp"
                    " where id=%s",
                    (fixture.run_id,),
                )
        other_run = None
        if association != "exact":
            other_run = conn.execute(
                "insert into node_runs(job_id, node_key, status, execution_generation, finished_at)"
                " values (%s, 'write_script', %s, %s,"
                " case when %s='settled' then current_timestamp else null end) returning id",
                (
                    fixture.job["id"],
                    "completed" if run_state == "settled" else "running",
                    fixture.job["execution_generation"],
                    run_state,
                ),
            ).fetchone()
        conn.execute(
            "update agent_execution_requests set state=%s, heartbeat_at=%s,"
            " finished_at=case when %s in ('done', 'cancelled') then current_timestamp"
            " else finished_at end where execution_id=%s",
            (request_state, stale, request_state, fixture.execution_id),
        )
        if association == "drift":
            conn.execute(
                "update agent_execution_requests set node_run_id=%s where execution_id=%s",
                (other_run["id"], fixture.execution_id),
            )
        elif association == "missing":
            conn.execute(
                "update agent_execution_requests set lease_id='lease-drift',"
                " execution_id='exec-drift', node_run_id=%s where execution_id=%s",
                (other_run["id"], fixture.execution_id),
            )
        conn.execute(
            "update agent_workers set last_seen_at=%s where worker_id='worker-spool'",
            (stale,),
        )
    job_db.update_job_node(fixture.job["id"], "write_script", status="completed")
    request_execution_id = "exec-drift" if association == "missing" else fixture.execution_id
    return request_execution_id, _snapshot(job_db, fixture, request_execution_id)


def _truth_case_is_busy(
    request_state: str, lease_state: str, run_state: str, association: str
) -> bool:
    if request_state != "reporting":
        return lease_state == "active" and run_state == "running" and association == "missing"
    exact_revoke = lease_state == "active" and run_state == "running" and association == "exact"
    completion_handoff = (
        lease_state == "released" and run_state == "settled" and association == "exact"
    )
    return not (exact_revoke or completion_handoff)


@pytest.mark.parametrize(
    ("request_state", "lease_state", "run_state", "association"),
    _TRUTH_CASES,
    ids=["-".join(case) for case in _TRUTH_CASES],
)
def test_reporting_candidate_truth_table(
    job_db,
    settings,
    request_state: str,
    lease_state: str,
    run_state: str,
    association: str,
) -> None:
    fixture = _reporting_fixture(job_db, settings)
    request_execution_id, before = _prepare_truth_case(
        fixture, request_state, lease_state, run_state, association
    )
    busy = _truth_case_is_busy(request_state, lease_state, run_state, association)

    preview = batch_rerun_preview(
        fixture.service,
        fixture.job["workspace_id"],
        [fixture.job["id"]],
        "write_script",
    )
    if busy:
        with pytest.raises(JobOperationError) as outcome:
            fixture.service.rerun(fixture.job["workspace_id"], fixture.job["id"], "write_script")
        assert outcome.value.reason_code == "busy"
        assert preview["eligible_count"] == 0
        assert preview["plans"][0]["planned_targets"] == []
        assert _snapshot(job_db, fixture, request_execution_id) == before
        assert int(job_db.get_job(fixture.job["id"])["execution_generation"]) == int(
            fixture.job["execution_generation"]
        )
        assert job_db.get_job_node(fixture.job["id"], "write_script")["status"] == "completed"
        if request_state == "reporting":
            assert _enqueue_current(fixture) is None
        if association != "exact":
            assert fixture.broker.sweep_expired_claims() == []
        assert _snapshot(job_db, fixture, request_execution_id) == before
        return

    result = fixture.service.rerun(fixture.job["workspace_id"], fixture.job["id"], "write_script")
    assert result["status"] == "succeeded"
    assert preview["eligible_count"] == 1
    assert preview["plans"][0]["planned_targets"] == ["write_script"]
    assert (
        int(job_db.get_job(fixture.job["id"])["execution_generation"])
        == int(fixture.job["execution_generation"]) + 1
    )
    assert job_db.get_job_node(fixture.job["id"], "write_script")["status"] == "pending"
    if request_state == "reporting" and lease_state == "active":
        revoked = _snapshot(job_db, fixture, request_execution_id)
        assert revoked["request"]["state"] == "cancelled"
        assert revoked["lease"]["status"] == "released"
        assert revoked["runs"][0]["status"] == "cancelled"
        assert _enqueue_current(fixture) is not None
    elif request_state == "reporting":
        assert _snapshot(job_db, fixture, request_execution_id) == before
        assert (
            fixture.broker.mark_done(
                fixture.execution_id,
                "worker-spool",
                fixture.lease_id,
                {"status": "completed"},
            )
            is not None
        )
        assert _enqueue_current(fixture) is not None
        assert _snapshot(job_db, fixture, request_execution_id)["request"]["state"] == "done"
    else:
        settled = _snapshot(job_db, fixture, request_execution_id)
        if request_state == "queued":
            assert settled["request"]["state"] == "cancelled"
            assert settled["lease"] == before["lease"]
            assert settled["runs"] == before["runs"]
        else:
            assert settled == before
    assert fixture.broker.sweep_expired_claims() == []


def _inject_run_identity_drift(fixture, lease_state: str, field: str) -> Any:
    job_db = fixture.service.job_db
    unrelated = None
    drift_value: Any = int(fixture.job["execution_generation"]) + 1
    if field == "job_id":
        unrelated = job_db.create_job(
            workflow_key="education_video_problems_generation",
            source_type="question",
            source_id="Q-run-identity",
            run_id=fixture.job["run_id"],
            title="Run identity drift target",
            node_keys=["write_script"],
            workspace_id=fixture.job["workspace_id"],
        )
        drift_value = str(unrelated["id"])
    elif field == "node_key":
        drift_value = "review_script"
    stale = fixture.service._now() - timedelta(minutes=10)
    if lease_state == "released":
        with write_transaction(job_db.dsn_identity) as conn:
            verdict = finish_lease(conn, fixture.lease_id, ExecutionResult("completed", 0))
        assert verdict.applied
    with job_db.connect() as conn:
        conn.execute(
            "update executor_leases set expires_at=%s where id=%s",
            (stale, fixture.lease_id),
        )
        conn.execute(
            f"update node_runs set {field}=%s where id=%s",
            (drift_value, fixture.run_id),
        )
        conn.execute(
            "update agent_execution_requests set heartbeat_at=%s where execution_id=%s",
            (stale, fixture.execution_id),
        )
        conn.execute(
            "update agent_workers set last_seen_at=%s where worker_id='worker-spool'",
            (stale,),
        )
    job_db.update_job_node(fixture.job["id"], "write_script", status="completed")
    return unrelated


@pytest.mark.parametrize("lease_state", ["active", "released"])
@pytest.mark.parametrize("field", ["execution_generation", "node_key", "job_id"])
def test_run_identity_drift_is_uncertain_and_busy_with_full_rollback(
    job_db, settings, lease_state: str, field: str
) -> None:
    fixture = _reporting_fixture(job_db, settings)
    unrelated = _inject_run_identity_drift(fixture, lease_state, field)
    with job_db._connect_read() as conn:
        states = read_reporting_lease_states(conn, [fixture.job["id"]], fixture.service._now())

    assert any(
        state.reporting_active and state.reporting_unmatched and not state.reporting_owned
        for state in states
    )
    _assert_busy_with_full_rollback(fixture, fixture.execution_id)
    assert _enqueue_current(fixture) is None
    if unrelated is not None:
        assert int(job_db.get_job(unrelated["id"])["execution_generation"]) == 0
