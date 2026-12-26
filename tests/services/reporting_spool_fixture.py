from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from server.app.agent_broker import AgentExecutionBroker, AgentExecutionRequest
from server.app.agent_control.registry import AgentWorkerRegistry
from server.app.executors.leases import ExecutorLeaseRepository
from server.app.services.job_artifact_mutation import JobArtifactMutationService
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.job_rerun import JobRerunService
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


def reporting_fixture(
    job_db,
    settings,
    *,
    node_key: str = "write_script",
    workspace_name: str = "spool-rerun",
    worker_id: str = "worker-spool",
) -> ReportingFixture:
    workspace = job_db.create_workspace(workspace_name)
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
        worker_id=worker_id,
        name=worker_id,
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
    claim = broker.claim(worker_id)
    assert claim is not None and claim.execution_id == execution_id
    assert broker.release_slot(execution_id, worker_id, claim.lease_id)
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
