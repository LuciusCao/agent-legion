"""Explicit target-workspace, read-only studio-agent tool routes (#1569).

These routes deliberately sit outside the generic ``secured()`` mount: a run
token's home binding still governs every legacy home tool, while this separate
surface authorizes the initiating user against the requested target on every
call. Only studio-agent scoped identities may enter; unknown and non-member
workspaces share the same 404 response.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import HTTPException

from server.app.auth.dependencies import require_studio_agent_scope
from server.app.auth.studio_agent_workspace_access import current_workspace_role
from server.app.jobs import JobQueries
from server.app.routes.job_list_contracts import JobCursor
from server.app.routes.skill_contracts import SkillDetailResponse
from server.app.routes.studio_agent_cross_workspace_contracts import (
    StudioAgentAccessibleWorkspacesResponse,
    StudioAgentTargetActiveWorkflowResponse,
    StudioAgentTargetJobDetail,
    StudioAgentTargetNodeCodeResponse,
)
from server.app.routes.studio_agent_job_tool_contracts import (
    StudioAgentArtifactResponse,
    StudioAgentJobCompareResponse,
    StudioAgentJobListResponse,
    StudioAgentJobLogsResponse,
)
from server.app.services.input_validation import has_control_characters, is_utf8_encodable
from server.app.services.studio_agent_cross_workspace_reads import StudioAgentCrossWorkspaceReads
from server.app.settings import Settings


def require_studio_agent_target_workspace(
    target_workspace_id: str,
    request: Request,
    user: Annotated[dict[str, Any], Depends(require_studio_agent_scope)],
) -> dict[str, Any]:
    """Require current viewer membership without applying the home binding."""
    if has_control_characters(target_workspace_id) or not is_utf8_encodable(target_workspace_id):
        raise HTTPException(status_code=404, detail="Workspace not found")
    job_db = request.app.state.job_db
    if (
        job_db.get_workspace(target_workspace_id) is None
        or current_workspace_role(job_db, target_workspace_id, user) is None
    ):
        raise HTTPException(status_code=404, detail="Workspace not found")
    return user


def create_studio_agent_cross_workspace_tools_router(
    job_db: JobQueries,
    settings: Settings,
    object_store: Any | None = None,
) -> APIRouter:
    router = APIRouter()
    target = APIRouter(dependencies=[Depends(require_studio_agent_target_workspace)])

    def _service() -> StudioAgentCrossWorkspaceReads:
        return StudioAgentCrossWorkspaceReads(job_db, settings, object_store=object_store)

    @router.get(
        "/studio-agent/tools/accessible-workspaces",
        response_model=StudioAgentAccessibleWorkspacesResponse,
    )
    def list_accessible_workspaces(
        user: Annotated[dict[str, Any], Depends(require_studio_agent_scope)],
    ) -> StudioAgentAccessibleWorkspacesResponse:
        result = _service().list_accessible_workspaces(user)
        return StudioAgentAccessibleWorkspacesResponse.model_validate(result)

    @target.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/workflow/active",
        response_model=StudioAgentTargetActiveWorkflowResponse,
    )
    def get_target_active_workflow(
        target_workspace_id: str,
    ) -> StudioAgentTargetActiveWorkflowResponse:
        result = _service().get_active_workflow(target_workspace_id)
        return StudioAgentTargetActiveWorkflowResponse.model_validate(result)

    @target.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/skills/{skill_key:path}",
        response_model=SkillDetailResponse,
    )
    def get_target_skill(
        target_workspace_id: str, skill_key: str, ref: str | None = None
    ) -> SkillDetailResponse:
        result = _service().get_skill(target_workspace_id, skill_key, ref=ref)
        return SkillDetailResponse.model_validate(result)

    @target.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/nodes/{node_key}/code",
        response_model=StudioAgentTargetNodeCodeResponse,
    )
    def get_target_node_code(
        target_workspace_id: str, node_key: str
    ) -> StudioAgentTargetNodeCodeResponse:
        result = _service().get_node_code(target_workspace_id, node_key)
        return StudioAgentTargetNodeCodeResponse.model_validate(result)

    @target.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/jobs",
        response_model=StudioAgentJobListResponse,
    )
    def list_target_jobs(
        target_workspace_id: str,
        status: str | None = None,
        limit: int = 20,
        cursor: JobCursor = None,
    ) -> StudioAgentJobListResponse:
        result = _service().list_jobs(
            target_workspace_id, status=status, limit=limit, cursor=cursor
        )
        return StudioAgentJobListResponse.model_validate(result)

    @target.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/jobs/compare",
        response_model=StudioAgentJobCompareResponse,
    )
    def compare_target_jobs(
        target_workspace_id: str, job_id_a: str, job_id_b: str
    ) -> StudioAgentJobCompareResponse:
        result = _service().compare_jobs(target_workspace_id, job_id_a, job_id_b)
        return StudioAgentJobCompareResponse.model_validate(result)

    @target.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/jobs/{job_id}",
        response_model=StudioAgentTargetJobDetail,
    )
    def get_target_job_detail(target_workspace_id: str, job_id: str) -> StudioAgentTargetJobDetail:
        result = _service().get_job_detail(target_workspace_id, job_id)
        return StudioAgentTargetJobDetail.model_validate(result)

    @target.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/jobs/{job_id}/logs",
        response_model=StudioAgentJobLogsResponse,
    )
    def get_target_node_logs(
        target_workspace_id: str,
        job_id: str,
        node_key: str | None = None,
        run_id: int | None = None,
    ) -> StudioAgentJobLogsResponse:
        result = _service().get_node_logs(
            target_workspace_id, job_id, node_key=node_key, run_id=run_id
        )
        return StudioAgentJobLogsResponse.model_validate(result)

    @target.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/jobs/{job_id}/artifacts/{artifact_name:path}",
        response_model=StudioAgentArtifactResponse,
    )
    def read_target_artifact(
        target_workspace_id: str, job_id: str, artifact_name: str
    ) -> StudioAgentArtifactResponse:
        result = _service().read_artifact(target_workspace_id, job_id, artifact_name)
        return StudioAgentArtifactResponse.model_validate(result)

    router.include_router(target)
    return router
