"""Explicit target-workspace reads for studio agents (#1569).

The route layer authorizes every target with the initiating user's current
membership. This service only composes the existing workflow/job read services
and their agent-safe payload trimming; it adds no persistence or SQL access.
"""

from __future__ import annotations

from typing import Any

from server.app.jobs import JobQueries
from server.app.services import job_artifact_names
from server.app.services.job_errors import NotFoundError
from server.app.services.studio_agent_job_tools import StudioAgentJobToolsService
from server.app.services.studio_agent_tools import StudioAgentToolsService
from server.app.settings import Settings


def has_control_characters(value: str) -> bool:
    return any(ord(character) < 0x20 or character == "\x7f" for character in value)


def _require_node_key(node_key: str) -> None:
    if has_control_characters(node_key):
        raise NotFoundError("Workflow node not found")


def _require_job_id(job_id: str) -> None:
    if not job_artifact_names.is_plausible_job_id(job_id):
        raise NotFoundError("Job not found")


class StudioAgentCrossWorkspaceReads:
    def __init__(
        self,
        job_db: JobQueries,
        settings: Settings,
        object_store: Any | None = None,
    ) -> None:
        self._job_db = job_db
        self._workflow = StudioAgentToolsService(job_db, settings)
        self._jobs = StudioAgentJobToolsService(job_db, settings, object_store=object_store)

    def list_accessible_workspaces(self, user: dict[str, Any]) -> dict[str, Any]:
        is_admin = user.get("role") == "admin"
        rows = self._job_db.list_studio_agent_workspace_roles(str(user["id"]), include_all=is_admin)
        return {
            "home_workspace_id": user.get("scoped_workspace_id"),
            "workspaces": [
                {
                    "id": str(row["id"]),
                    "name": str(row["name"]),
                    "effective_role": "admin" if is_admin else str(row["member_role"]),
                }
                for row in rows
            ],
        }

    def get_active_workflow(self, target_workspace_id: str) -> dict[str, Any]:
        payload = self._workflow.get_active_revision(target_workspace_id)
        return {
            "state": payload["state"],
            "revision": payload.get("revision"),
            "workflow": payload.get("workflow"),
        }

    def get_node_code(self, target_workspace_id: str, node_key: str) -> dict[str, Any]:
        _require_node_key(node_key)
        return self._workflow.get_node_code_state(
            target_workspace_id, target_workspace_id, node_key
        )

    def list_jobs(
        self,
        target_workspace_id: str,
        *,
        status: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        return self._jobs.list_jobs(target_workspace_id, status=status, limit=limit, cursor=cursor)

    def get_job_detail(self, target_workspace_id: str, job_id: str) -> dict[str, Any]:
        _require_job_id(job_id)
        detail = self._jobs.get_job_detail(target_workspace_id, job_id)
        detail.pop("suggested_actions", None)
        return detail

    def get_node_logs(
        self,
        target_workspace_id: str,
        job_id: str,
        *,
        node_key: str | None = None,
        run_id: int | None = None,
    ) -> dict[str, Any]:
        _require_job_id(job_id)
        if node_key is not None:
            _require_node_key(node_key)
        return self._jobs.get_node_logs(
            target_workspace_id, job_id, node_key=node_key, run_id=run_id
        )

    def read_artifact(
        self, target_workspace_id: str, job_id: str, artifact_name: str
    ) -> dict[str, Any]:
        _require_job_id(job_id)
        return self._jobs.read_artifact(target_workspace_id, job_id, artifact_name)

    def compare_jobs(
        self, target_workspace_id: str, job_id_a: str, job_id_b: str
    ) -> dict[str, Any]:
        _require_job_id(job_id_a)
        _require_job_id(job_id_b)
        return self._jobs.compare_jobs(target_workspace_id, job_id_a, job_id_b)
