from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from server.app.services.job_batch_operations import BatchOpsExecutors, JobBatchOpsFeeder
from server.app.services.job_packages import JobPackageService
from server.app.services.job_service_factory import JobServices
from server.app.services.node_memo_reuse import memo_force_recompute
from server.app.services.workspace_execution_configuration import (
    WorkspaceExecutionConfigurationService,
)
from server.app.workflows.definition import workflow_definition_from_mapping
from server.app.workflows.revision_format import serialize_definition

WORKSPACE = "memo-rerun-api"
NODE_KEYS = ["a", "b", "other"]


def _workspace(client: TestClient) -> str:
    response = client.post("/api/workspaces", json={"id": WORKSPACE, "name": "Memo rerun"})
    assert response.status_code == 200, response.text
    return WORKSPACE


def _definition():
    return workflow_definition_from_mapping(
        {
            "key": WORKSPACE,
            "label": "Memo rerun",
            "nodes": {
                "_start": {"type": "start"},
                "a": {"type": "code", "memoize": True, "outputs": ["a.json"]},
                "b": {
                    "type": "code",
                    "memoize": True,
                    "inputs": ["a.json"],
                    "outputs": ["b.json"],
                },
                "other": {"type": "code", "memoize": True, "outputs": ["other.json"]},
            },
            "edges": [
                {"from": "_start", "to": "a"},
                {"from": "a", "to": "b"},
                {"from": "_start", "to": "other"},
            ],
        }
    )


def _job(client: TestClient, source_id: str) -> str:
    with client.app.state.job_db.write() as conn:
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id, status,"
            " workflow_definition_snapshot_json) values (%s, %s, 'test', %s, 'completed', %s)",
            (source_id, WORKSPACE, source_id, serialize_definition(_definition())),
        )
        for node_key in NODE_KEYS:
            conn.execute(
                "insert into job_nodes(job_id, node_key, status) values (%s, %s, 'completed')",
                (source_id, node_key),
            )
    return source_id


def _fail_a(client: TestClient, job_id: str) -> None:
    job_db = client.app.state.job_db
    job_db.update_job_node(job_id, "a", status="pending")
    run = job_db.start_node_run(job_id, "a", ["cmd"], "logs/memo-rerun-a.log")
    assert run is not None
    with job_db.write() as conn:
        conn.execute(
            "update node_runs set status='failed', error_message='boom',"
            " failure_category='technical', failure_detail='timeout',"
            " finished_at=current_timestamp where id=%s",
            (run["id"],),
        )
        conn.execute(
            "update job_nodes set status='failed', error_message='boom'"
            " where job_id=%s and node_key='a'",
            (job_id,),
        )
        conn.execute("update jobs set status='failed' where id=%s", (job_id,))


def _nodes(client: TestClient, job_id: str):
    return {row["node_key"]: row for row in client.app.state.job_db.list_job_nodes(job_id)}


def _assert_actual_force_closure(client: TestClient, job_id: str) -> None:
    nodes = _nodes(client, job_id)
    assert nodes["a"]["status"] == "pending" and memo_force_recompute(nodes["a"])
    assert nodes["b"]["status"] == "stale" and memo_force_recompute(nodes["b"])
    assert nodes["other"]["status"] == "completed" and not memo_force_recompute(nodes["other"])


def _drain(client: TestClient) -> None:
    job_db = client.app.state.job_db
    settings = client.app.state.settings
    services = JobServices(
        job_db,
        settings,
        WorkspaceExecutionConfigurationService(job_db, settings),
        None,
        None,
    )
    feeder = JobBatchOpsFeeder(
        job_db,
        settings,
        BatchOpsExecutors(
            rerun=services.rerun,
            deletion=services.deletion,
            execution=services.execution,
            pause=services.pause,
            upgrade=services.workflow_upgrade,
            packages=JobPackageService(job_db, settings),
            approvals=services.approvals,
        ),
    )
    for _ in range(20):
        if not feeder.consume_once():
            return
    raise AssertionError("batch operation did not quiesce")


def test_single_rerun_defaults_to_legacy_and_force_marks_only_actual_closure(client) -> None:
    _workspace(client)
    job_id = _job(client, "single")

    legacy = client.post(f"/api/jobs/{job_id}/nodes/a/rerun")
    assert legacy.status_code == 200, legacy.text
    assert all(not memo_force_recompute(row) for row in _nodes(client, job_id).values())

    forced = client.post(f"/api/jobs/{job_id}/nodes/a/rerun", json={"force_recompute": True})
    assert forced.status_code == 200, forced.text
    _assert_actual_force_closure(client, job_id)


def test_sync_batch_and_failure_category_propagate_force(client) -> None:
    _workspace(client)
    batch_job = _job(client, "batch")
    batch = client.post(
        f"/api/workspaces/{WORKSPACE}/jobs/batch-rerun",
        json={"job_ids": [batch_job], "node_key": "a", "force_recompute": True},
    )
    assert batch.status_code == 200, batch.text
    _assert_actual_force_closure(client, batch_job)

    failure_job = _job(client, "failure")
    _fail_a(client, failure_job)
    failure = client.post(
        f"/api/workspaces/{WORKSPACE}/jobs/rerun-by-failure",
        json={"category": "technical", "job_ids": [failure_job], "force_recompute": True},
    )
    assert failure.status_code == 200, failure.text
    _assert_actual_force_closure(client, failure_job)


@pytest.mark.parametrize("kind", ["batch-rerun", "rerun-by-failure"])
def test_accepted_202_freezes_and_replays_force(client, monkeypatch, kind: str) -> None:
    monkeypatch.setattr(
        "server.app.services.job_batch_operations.service.BATCH_OPS_ASYNC_THRESHOLD", 0
    )
    _workspace(client)
    job_id = _job(client, f"async-{kind}")
    if kind == "batch-rerun":
        payload = {"job_ids": [job_id], "node_key": "a", "force_recompute": True}
    else:
        _fail_a(client, job_id)
        payload = {"category": "technical", "job_ids": [job_id], "force_recompute": True}

    accepted = client.post(f"/api/workspaces/{WORKSPACE}/jobs/{kind}", json=payload)
    assert accepted.status_code == 202, accepted.text
    operation = accepted.json()["operation"]
    stored = client.app.state.job_db.get_job_batch_operation(operation["id"])
    params = json.loads(str(stored["target_spec_json"]))["params"]
    assert params["force_recompute"] is True

    _drain(client)

    _assert_actual_force_closure(client, job_id)
    assert not client.app.state.job_db.list_latest_job_node_memo_events(job_id)


def test_force_requests_keep_existing_authentication(anon_client) -> None:
    assert (
        anon_client.post("/api/jobs/j1/nodes/a/rerun", json={"force_recompute": True}).status_code
        == 401
    )
    assert (
        anon_client.post(
            f"/api/workspaces/{WORKSPACE}/jobs/batch-rerun",
            json={"job_ids": ["j1"], "node_key": "a", "force_recompute": True},
        ).status_code
        == 401
    )
    assert (
        anon_client.post(
            f"/api/workspaces/{WORKSPACE}/jobs/rerun-by-failure",
            json={"category": "technical", "force_recompute": True},
        ).status_code
        == 401
    )
