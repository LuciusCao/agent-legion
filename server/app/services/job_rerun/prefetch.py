"""Bulk prefetch for rerun planning, including reporting ownership."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from server.app.agent_broker.reporting_spool import ReportingLeaseState
from server.app.services.job_rerun.preview_checks import PreviewDefinitions

if TYPE_CHECKING:
    from server.app.services.job_rerun import JobRerunService


@dataclass
class PrefetchedRerunState:
    jobs: dict[str, dict[str, Any]]
    nodes_by_job: dict[str, list[dict[str, Any]]]
    lease_states: list[ReportingLeaseState]
    generations_by_job: dict[str, int]
    definitions: PreviewDefinitions


def prefetch_rerun_state(service: JobRerunService, ids: Collection[str]) -> PrefetchedRerunState:
    ordered = list(ids)
    jobs = service.job_db.list_job_rerun_states_for_jobs("", ordered)
    lease_states = service.lease_repo.reporting_lease_states_for_jobs(ordered, service._now())
    nodes_by_job = service.job_db.list_job_node_states_for_jobs(ordered)
    generations_by_job: dict[str, int] = {}
    for workspace_id in {str(job["workspace_id"]) for job in jobs.values()}:
        running_ids = [
            job_id
            for job_id, job in jobs.items()
            if str(job["workspace_id"]) == workspace_id
            and any(node["status"] == "running" for node in nodes_by_job.get(job_id, []))
        ]
        if running_ids:
            generations_by_job.update(
                {
                    str(job["id"]): int(job["execution_generation"])
                    for job in service.job_db.list_jobs_by_ids(workspace_id, running_ids)
                }
            )
    return PrefetchedRerunState(
        jobs=jobs,
        nodes_by_job=nodes_by_job,
        lease_states=lease_states,
        generations_by_job=generations_by_job,
        definitions=PreviewDefinitions(service),
    )
