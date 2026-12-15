"""Full-session, member-safe read composition for Studio chat."""

from __future__ import annotations

from typing import Any

from pydantic import TypeAdapter

from server.app.auth.studio_agent_workspace_access import current_workspace_role
from server.app.services.job_errors import NotFoundError
from server.app.services.run_service import RunService
from server.app.services.studio_agent_action_requests import StudioAgentActionRequestsService
from server.app.services.studio_agent_cross_workspace_reads import (
    StudioAgentCrossWorkspaceReads,
    has_control_characters,
)
from server.app.services.studio_agent_release_reads import StudioAgentReleaseReads
from server.app.studio_chat.authoring_access import StudioChatTargetAuthoringReads
from server.app.studio_chat.workspace_home import resolve_workspace_home


class StudioChatWorkspaceAccess:
    def __init__(self, job_db: Any, settings: Any) -> None:
        from server.app.routes.studio_agent_action_request_contracts import StudioAgentAction

        self._job_db = job_db
        self._reads = StudioAgentCrossWorkspaceReads(job_db, settings)
        self._release_reads = StudioAgentReleaseReads(job_db, None, RunService(job_db, settings))
        self._actions = StudioAgentActionRequestsService(
            job_db,
            None,
            None,
            None,
            TypeAdapter(StudioAgentAction).validate_python,
            settings,
        )

    def list_workspaces(
        self, home_workspace_id: str, user: dict[str, Any], session_id: str | None = None
    ) -> dict[str, Any]:
        is_admin = user.get("role") == "admin"
        home_workspace_id = resolve_workspace_home(
            self._job_db, home_workspace_id, user, session_id
        )
        rows = self._job_db.list_studio_agent_workspace_roles(str(user["id"]), include_all=is_admin)
        return {
            "home_workspace_id": home_workspace_id,
            "workspaces": [
                {
                    "id": str(row["id"]),
                    "name": str(row["name"]),
                    "effective_role": "admin" if is_admin else str(row["member_role"]),
                }
                for row in rows
            ],
        }

    def _require_target(self, target_workspace_id: str, user: dict[str, Any]) -> None:
        if has_control_characters(target_workspace_id):
            raise NotFoundError("Workspace not found")
        if (
            self._job_db.get_workspace(target_workspace_id) is None
            or current_workspace_role(self._job_db, target_workspace_id, user) is None
        ):
            raise NotFoundError("Workspace not found")

    def active_workflow(self, target_workspace_id: str, user: dict[str, Any]) -> dict[str, Any]:
        self._require_target(target_workspace_id, user)
        return self._reads.get_active_workflow(target_workspace_id)

    def authoring_target(
        self, target_workspace_id: str, user: dict[str, Any]
    ) -> StudioChatTargetAuthoringReads:
        self._require_target(target_workspace_id, user)
        return StudioChatTargetAuthoringReads(target_workspace_id, self._job_db, self._reads)

    def action_request(self, request_id: str, user: dict[str, Any]) -> dict[str, Any]:
        if has_control_characters(request_id):
            raise NotFoundError("Action request not found")
        row = self._job_db.get_studio_agent_action_request(request_id)
        if row is None or str(row["requested_by"]) != str(user["id"]):
            raise NotFoundError("Action request not found")
        record = self._actions.get(str(row["target_workspace_id"]), request_id, user)
        role = current_workspace_role(self._job_db, str(row["target_workspace_id"]), user)
        if (
            row["status"] in {"confirming", "confirmed"}
            and role in {"editor", "admin"}
            and row["confirmation_key"]
        ):
            record["confirmation_key"] = str(row["confirmation_key"])
        return {"request": record}

    def expansion_items(
        self,
        target_workspace_id: str,
        run_id: str,
        user: dict[str, Any],
        *,
        cursor: int,
        limit: int,
    ) -> dict[str, Any]:
        self._require_target(target_workspace_id, user)
        return self._release_reads.preview_expansion(
            target_workspace_id, run_id, cursor=cursor, limit=limit
        )
