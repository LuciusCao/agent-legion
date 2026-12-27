"""Lease-bound presigned artifact-spec refresh over the existing heartbeat."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.app.agent_broker import AgentExecutionBroker, AgentExecutionRequest
from server.app.db.schema import init_db
from server.app.db.transaction import write_transaction
from server.app.routes.agent_worker_claims import create_agent_worker_claim_router
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from tests.fakes.storage import FakeObjectStorage
from tests.postgres_support import TEST_DATABASE_URL
from worker.host.heartbeat_ops import HeartbeatOperations


def _seed_request(lease_id: str = "lease-1") -> None:
    init_db(TEST_DATABASE_URL)
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute(
            "insert into workspaces(id, name) values ('ws-1', 'ws') on conflict do nothing"
        )
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id, execution_generation)"
            " values ('job-1', 'ws-1', 's', 's1', 7)"
        )
        conn.execute("insert into job_nodes(job_id, node_key) values ('job-1', 'node_a')")
    broker = AgentExecutionBroker(TEST_DATABASE_URL, data_dir=Path("/tmp/unused-refresh"))
    execution_id = broker.enqueue(
        AgentExecutionRequest(
            workspace_id="ws-1",
            job_id="job-1",
            workflow_key="ws-1",
            node_key="node_a",
            agent_id="node_a",
            agent_definition_hash="hash",
            execution_id="exec-1",
            execution_generation=7,
            profile_source="node",
            runtime="velites",
            manifest={
                "job_id": "job-1",
                "workspace_id": "ws-1",
                "execution_id": "exec-1",
                "expected_outputs": ["nested/out.json"],
                "execution": {
                    "runtime": "velites",
                    "provider": "gateway",
                    "model": "test-model",
                    "timeout_seconds": 7200,
                },
            },
        )
    )
    assert execution_id == "exec-1"
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute(
            "update agent_execution_requests set worker_id='w1', state='reporting',"
            " lease_id=%s, execution_generation=7 where execution_id='exec-1'",
            (lease_id,),
        )
        run = conn.execute(
            "insert into node_runs(job_id, node_key, status, execution_generation)"
            " values ('job-1', 'node_a', 'running', 7) returning id"
        ).fetchone()
        conn.execute(
            "insert into executor_leases(id, execution_id, executor_id, workspace_id, job_id,"
            " node_key, node_run_id, status, acquired_at, heartbeat_at, expires_at,"
            " execution_generation) values (%s, 'exec-1', 'agent:node_a', 'ws-1', 'job-1',"
            " 'node_a', %s, 'active', current_timestamp, current_timestamp,"
            " current_timestamp + interval '1 hour', 7)",
            (lease_id, run["id"]),
        )
        conn.execute(
            "update agent_execution_requests set node_run_id=%s where execution_id='exec-1'",
            (run["id"],),
        )


def _client(
    store: JobArtifactObjectStore, *, protocol: int = 10, lease_id: str = "lease-1"
) -> TestClient:
    broker = MagicMock(database_dsn=TEST_DATABASE_URL)
    broker.heartbeat.return_value = True
    broker.cancelled_code_executions.return_value = []
    app = FastAPI()
    app.include_router(
        create_agent_worker_claim_router(
            broker,
            MagicMock(),
            lambda request, worker_id=None, **kwargs: {
                "worker_id": "w1",
                "protocol_version": protocol,
            },
            lambda request: lease_id,
            store,
        )
    )
    return TestClient(app)


class _ClientBridge(HeartbeatOperations):
    def __init__(self, client: TestClient) -> None:
        self.client = client

    def request(self, method: str, path: str, **kwargs):
        response = self.client.request(
            method,
            path.removeprefix("/api"),
            content=kwargs.get("data"),
            headers=kwargs.get("headers"),
        )
        return response.status_code, response.content


def test_heartbeat_refreshes_same_staging_spec_without_persisting_url() -> None:
    _seed_request()
    storage = FakeObjectStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    client = _client(store)

    status, specs = _ClientBridge(client).refresh_artifact_uploads("exec-1", "lease-1")

    assert status == 200
    spec = specs["nested/out.json"]
    assert spec["storage_key"] == "jobs-staging/ws-1/job-1/lease-1/worker/nested/out.json.gz"
    assert spec["url"].endswith("jobs-staging/ws-1/job-1/lease-1/worker/nested/out.json.gz")
    assert storage.put_expiries == [8100]
    with write_transaction(TEST_DATABASE_URL) as conn:
        stored = conn.execute(
            "select manifest_json from agent_execution_requests where execution_id='exec-1'"
        ).fetchone()
    assert "artifact_uploads" not in json.loads(stored["manifest_json"])
    assert "s3.test" not in stored["manifest_json"]


def test_heartbeat_refresh_rechecks_exact_lease() -> None:
    _seed_request(lease_id="lease-current")
    store = JobArtifactObjectStore(TEST_DATABASE_URL, FakeObjectStorage())
    client = _client(store, lease_id="lease-stale")

    response = client.post("/agent-executions/exec-1/heartbeat", json={"artifact_uploads": True})

    assert response.status_code == 409


def test_heartbeat_refresh_rejects_stale_generation_with_active_lease() -> None:
    _seed_request()
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute("update jobs set execution_generation=8 where id='job-1'")
    store = JobArtifactObjectStore(TEST_DATABASE_URL, FakeObjectStorage())
    client = _client(store)

    response = client.post("/agent-executions/exec-1/heartbeat", json={"artifact_uploads": True})

    assert response.status_code == 409


def test_heartbeat_refresh_is_opt_in_and_protocol_gated() -> None:
    _seed_request()
    storage = FakeObjectStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    old_client = _client(store, protocol=9)
    response = old_client.post(
        "/agent-executions/exec-1/heartbeat", json={"artifact_uploads": True}
    )
    assert response.status_code == 200
    assert "artifact_uploads" not in response.json()
    current_client = _client(store)
    response = current_client.post("/agent-executions/exec-1/heartbeat")
    assert response.status_code == 200
    assert "artifact_uploads" not in response.json()
    assert storage.presigned == []
