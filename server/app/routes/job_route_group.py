from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from server.app.events import JobEventManager
from server.app.jobs import JobQueries
from server.app.routes.external_artifacts import create_external_artifact_router
from server.app.routes.failed_node_runs import create_failed_node_runs_router
from server.app.routes.job_approvals import create_job_approvals_router
from server.app.routes.job_artifacts import create_job_artifacts_router
from server.app.routes.job_batch_operations import create_job_batch_operations_router
from server.app.routes.job_batch_operations_retry import (
    create_job_batch_operations_retry_router,
)
from server.app.routes.job_batches import create_job_batches_router
from server.app.routes.job_invalid_paths import create_job_invalid_paths_router
from server.app.routes.job_labels import create_job_labels_router
from server.app.routes.job_mutations import create_job_mutations_router
from server.app.routes.job_pause_batch import create_job_pause_router
from server.app.routes.job_rerun_preview import create_batch_rerun_preview_router
from server.app.routes.job_snapshot import create_job_snapshot_router
from server.app.routes.job_stress_events import create_job_stress_events_router
from server.app.routes.job_workflow_upgrade import create_job_workflow_upgrade_router
from server.app.routes.job_workflow_upgrade_batch import (
    create_job_workflow_upgrade_batch_router,
)
from server.app.routes.jobs import create_jobs_router
from server.app.routes.runs import create_runs_router
from server.app.routes.token_usage import create_token_usage_router
from server.app.routes.workspace_runs import create_workspace_runs_router
from server.app.services.artifact_store import ArtifactStore
from server.app.services.external_artifact_access import ExternalArtifactAccessService
from server.app.services.job_service_factory import JobServices
from server.app.services.workspace_execution_configuration import (
    WorkspaceExecutionConfigurationService,
)
from server.app.settings import Settings


def include_job_routes(
    router: APIRouter,
    job_db: JobQueries,
    settings: Settings,
    workspace_execution_configuration: WorkspaceExecutionConfigurationService,
    job_event_manager: JobEventManager | None,
    job_event_buffer: Any | None = None,
    artifact_store: ArtifactStore | None = None,
    object_store: Any = None,
    materials_service: Any = None,
) -> None:
    services = JobServices(
        job_db,
        settings,
        workspace_execution_configuration,
        job_event_manager,
        job_event_buffer,
        artifact_store=artifact_store,
        object_store=object_store,
        materials_service=materials_service,
    )

    router.include_router(create_job_batches_router(services.intake))
    router.include_router(create_jobs_router(services.queries))
    # #946: the batch-ops async read surface (status poll + per-job results);
    # the write side stays on the effecting routers below. #1358: the
    # retry-failed requeue endpoint (terminal ops only, always 202).
    router.include_router(create_job_batch_operations_router(job_db))
    router.include_router(create_job_batch_operations_retry_router(job_db))
    router.include_router(
        create_job_mutations_router(
            services.queries, services.rerun, services.deletion, services.execution
        )
    )
    router.include_router(create_job_pause_router(services.pause))
    router.include_router(create_job_approvals_router(services.approvals))
    router.include_router(create_job_labels_router(services.labels, services.label_catalog))
    router.include_router(create_job_snapshot_router(services.list_queries))
    stress_router = create_job_stress_events_router(job_event_buffer)
    if stress_router is not None:
        router.include_router(stress_router)
    router.include_router(
        create_job_workflow_upgrade_router(services.queries, services.workflow_upgrade)
    )
    router.include_router(create_job_workflow_upgrade_batch_router(services.workflow_upgrade))
    router.include_router(create_job_artifacts_router(services.artifacts, settings, services.logs))
    # #631: workspace-prefixed read surface for external systems (status +
    # manifest + raw). Mounted in job_group so require_workspace_access applies
    # (the #626 workspace API token uses it unchanged); the service adds the
    # explicit job.workspace_id comparison that /jobs/{job_id}-shaped routes
    # cannot get from the path-param guard.
    router.include_router(
        create_external_artifact_router(
            ExternalArtifactAccessService(
                job_db, settings, object_store=object_store, artifact_service=services.artifacts
            )
        )
    )
    router.include_router(create_token_usage_router(services.queries, settings))
    router.include_router(create_job_invalid_paths_router(services.artifacts))
    router.include_router(create_workspace_runs_router(services.queries))
    router.include_router(create_runs_router(services.runs))
    router.include_router(create_failed_node_runs_router(job_db, services.rerun))
    router.include_router(create_batch_rerun_preview_router(services.rerun))
