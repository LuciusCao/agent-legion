"""Conservative candidacy for drifted reporting request/lease identities."""

from __future__ import annotations

from datetime import timedelta
from itertools import combinations
from typing import Any

import pytest

from server.app.agent_broker import AgentExecutionRequest
from server.app.agent_broker.reporting_spool import read_reporting_lease_states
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
        "lease": dict(lease),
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
