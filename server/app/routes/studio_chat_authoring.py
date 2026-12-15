"""Full-session reads for reviewing explicit-target authoring suggestions."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from server.app.auth.dependencies import reject_studio_agent_scope
from server.app.routes.skill_contracts import SkillDetailResponse
from server.app.routes.studio_agent_authoring_reads import (
    StudioAgentTargetSharedMaterialsResponse,
)
from server.app.routes.studio_agent_cross_workspace_contracts import (
    StudioAgentTargetNodeCodeResponse,
)
from server.app.routes.studio_agent_draft_tools import StudioAgentWorkflowDraftResponse
from server.app.routes.studio_chat_authoring_contracts import (
    StudioAgentSkillVersionPreviewResponse,
)
from server.app.studio_chat.authoring_access import StudioChatTargetAuthoringReads
from server.app.studio_chat.service import StudioChatService
from server.app.studio_chat.session_access import studio_chat_settings
from server.app.studio_chat.skill_version_preview import preview_skill_version_request
from server.app.studio_chat.workspace_access import StudioChatWorkspaceAccess


def create_studio_chat_authoring_router(service: StudioChatService) -> APIRouter:
    router = APIRouter(dependencies=[Depends(reject_studio_agent_scope)])
    user_dependency = Annotated[dict[str, Any], Depends(reject_studio_agent_scope)]

    def _target(
        workspace_id: str, target_workspace_id: str, user: dict[str, Any]
    ) -> StudioChatTargetAuthoringReads:
        del workspace_id
        access = StudioChatWorkspaceAccess(service.db, studio_chat_settings(service))
        return access.authoring_target(target_workspace_id, user)

    @router.get(
        "/workspaces/{workspace_id}/studio-chat/target-workspaces/{target_workspace_id}/workflow/draft",
        response_model=StudioAgentWorkflowDraftResponse,
    )
    def read_target_workflow_draft(
        workspace_id: str, target_workspace_id: str, user: user_dependency
    ) -> StudioAgentWorkflowDraftResponse:
        return StudioAgentWorkflowDraftResponse.model_validate(
            _target(workspace_id, target_workspace_id, user).workflow_draft()
        )

    @router.get(
        "/workspaces/{workspace_id}/studio-chat/target-workspaces/{target_workspace_id}/nodes/{node_key}/code",
        response_model=StudioAgentTargetNodeCodeResponse,
    )
    def read_target_node_code(
        workspace_id: str, target_workspace_id: str, node_key: str, user: user_dependency
    ) -> StudioAgentTargetNodeCodeResponse:
        return StudioAgentTargetNodeCodeResponse.model_validate(
            _target(workspace_id, target_workspace_id, user).node_code(node_key)
        )

    @router.get(
        "/workspaces/{workspace_id}/studio-chat/target-workspaces/{target_workspace_id}/skills/{skill_key:path}",
        response_model=SkillDetailResponse,
    )
    def read_target_skill(
        workspace_id: str, target_workspace_id: str, skill_key: str, user: user_dependency
    ) -> SkillDetailResponse:
        return SkillDetailResponse.model_validate(
            _target(workspace_id, target_workspace_id, user).skill(skill_key)
        )

    @router.get(
        "/workspaces/{workspace_id}/studio-chat/target-workspaces/{target_workspace_id}/action-requests/{request_id}/skill-version-preview",
        response_model=StudioAgentSkillVersionPreviewResponse,
    )
    def preview_target_skill_version(
        workspace_id: str,
        target_workspace_id: str,
        request_id: str,
        user: user_dependency,
    ) -> StudioAgentSkillVersionPreviewResponse:
        del workspace_id
        access = StudioChatWorkspaceAccess(service.db, studio_chat_settings(service))
        return StudioAgentSkillVersionPreviewResponse.model_validate(
            preview_skill_version_request(access, target_workspace_id, request_id, user)
        )

    @router.get(
        "/workspaces/{workspace_id}/studio-chat/target-workspaces/{target_workspace_id}/skills-shared",
        response_model=StudioAgentTargetSharedMaterialsResponse,
    )
    def read_target_shared_materials(
        workspace_id: str, target_workspace_id: str, user: user_dependency
    ) -> StudioAgentTargetSharedMaterialsResponse:
        return StudioAgentTargetSharedMaterialsResponse.model_validate(
            _target(workspace_id, target_workspace_id, user).shared_materials()
        )

    return router
