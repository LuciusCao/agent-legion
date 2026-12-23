from __future__ import annotations

from fastapi import APIRouter

from server.app.routes.job_list import create_job_list_router
from server.app.services.job_list_queries import JobListQueryService


def create_job_snapshot_router(job_list_queries: JobListQueryService) -> APIRouter:
    return create_job_list_router(job_list_queries)
