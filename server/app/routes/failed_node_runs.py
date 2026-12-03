from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from server.app.auth.dependencies import reject_studio_agent_scope, require_user
from server.app.jobs import JobQueries
from server.app.routes.failed_node_run_contracts import (
    FailedNodeRunItem,
    FailedNodeRunsResponse,
    FailedRunCursorParam,
)
from server.app.routes.job_batch_operations import ACCEPTED_202, accepted_202_response
from server.app.routes.job_rerun_by_failure_contracts import (
    JobRerunByFailureRequest,
    JobRerunByFailureResponse,
    JobRerunByFailureResultResponse,
)
from server.app.services import job_batch_operations as batch_ops_async
from server.app.services.failed_node_runs import FailedNodeRunQueryService
from server.app.services.job_rerun import JobRerunService


def create_failed_node_runs_router(
    job_db: JobQueries,
    job_rerun: JobRerunService,
) -> APIRouter:
    router = APIRouter()
    queries = FailedNodeRunQueryService(job_db)

    @router.get(
        "/workspaces/{workspace_id}/failed-node-runs",
        response_model=FailedNodeRunsResponse,
    )
    def list_failed_node_runs(
        workspace_id: str,
        # #735 review P2 (cluster): empty-string filter forms 422 — the query
        # layer's `if category` / `if detail` would otherwise silently drop
        # the clause and return the unfiltered list.
        category: Annotated[str | None, Query(min_length=1)] = None,
        detail: Annotated[str | None, Query(min_length=1)] = None,
        since: datetime | None = None,
        # #713: keyset-paged — one page never walks more than limit + 1
        # matching runs; follow next_cursor for the rest.
        limit: Annotated[int, Query(ge=1, le=1000)] = 500,
        cursor: FailedRunCursorParam = None,
    ) -> FailedNodeRunsResponse:
        rows, next_cursor = queries.list_failed_node_runs_page(
            workspace_id,
            limit=limit,
            cursor=cursor,
            category=category,
            detail=detail,
            since=since,
        )
        return FailedNodeRunsResponse(
            runs=[FailedNodeRunItem(**row) for row in rows], next_cursor=next_cursor
        )

    @router.post(
        "/workspaces/{workspace_id}/jobs/rerun-by-failure",
        response_model=JobRerunByFailureResponse,
        responses=ACCEPTED_202,
        dependencies=[Depends(reject_studio_agent_scope)],
    )
    def rerun_jobs_by_failure_category(
        workspace_id: str,
        payload: JobRerunByFailureRequest,
        user: Annotated[dict[str, Any], Depends(require_user)],
    ) -> JobRerunByFailureResponse | JSONResponse:
        # Only a bounded prefix is resolved here; large filter/failure
        # selections freeze their keyset bounds for incremental feeder reads.
        scope, operation = batch_ops_async.dispatch_rerun_by_failure(
            job_db,
            workspace_id,
            category=payload.category,
            strategy=payload.strategy,
            from_node_key=payload.from_node_key,
            job_ids=payload.job_ids,
            job_filter=payload.filter.to_filter() if payload.filter is not None else None,
            exclude_ids=payload.exclude_ids,
            created_by=f"user:{user['id']}",
        )
        if operation is not None:
            return accepted_202_response(job_db, operation)
        if not scope and (payload.job_ids or payload.filter is not None):
            return JobRerunByFailureResponse(results=[])
        results = job_rerun.rerun_by_failure_category(
            workspace_id,
            payload.category,
            strategy=payload.strategy,
            job_ids=scope,
            from_node_key=payload.from_node_key,
        )
        return JobRerunByFailureResponse(
            results=[JobRerunByFailureResultResponse.model_validate(result) for result in results]
        )

    return router
