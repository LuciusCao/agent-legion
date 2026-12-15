"""Full-session Studio chat reads for cross-workspace UI cards."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from server.app.auth.dependencies import reject_studio_agent_scope
from server.app.routes.studio_agent_action_request_contracts import (
    StudioAgentActionRequestResponse,
    StudioAgentRunExpansionItemsResponse,
)
from server.app.routes.studio_agent_cross_workspace_contracts import (
    StudioAgentAccessibleWorkspacesResponse,
    StudioAgentTargetActiveWorkflowResponse,
)
from server.app.studio_chat.service import StudioChatService
from server.app.studio_chat.session_access import studio_chat_settings
from server.app.studio_chat.workspace_access import StudioChatWorkspaceAccess


def create_studio_chat_workspace_router(service: StudioChatService) -> APIRouter:
    router = APIRouter(dependencies=[Depends(reject_studio_agent_scope)])
    user_dependency = Annotated[dict[str, Any], Depends(reject_studio_agent_scope)]

    def _access() -> StudioChatWorkspaceAccess:
        return StudioChatWorkspaceAccess(service.db, studio_chat_settings(service))

    @router.get(
        "/workspaces/{workspace_id}/studio-chat/accessible-workspaces",
        response_model=StudioAgentAccessibleWorkspacesResponse,
    )
    def list_accessible_workspaces(
        workspace_id: str,
        user: user_dependency,
        session_id: Annotated[str | None, Query()] = None,
    ) -> StudioAgentAccessibleWorkspacesResponse:
        return StudioAgentAccessibleWorkspacesResponse.model_validate(
            _access().list_workspaces(workspace_id, user, session_id)
        )

    @router.get(
        "/workspaces/{workspace_id}/studio-chat/target-workspaces/{target_workspace_id}/workflow/active",
        response_model=StudioAgentTargetActiveWorkflowResponse,
    )
    def read_target_workflow(
        workspace_id: str, target_workspace_id: str, user: user_dependency
    ) -> StudioAgentTargetActiveWorkflowResponse:
        del workspace_id
        return StudioAgentTargetActiveWorkflowResponse.model_validate(
            _access().active_workflow(target_workspace_id, user)
        )

    @router.get(
        "/workspaces/{workspace_id}/studio-chat/action-requests/{request_id}",
        response_model=StudioAgentActionRequestResponse,
    )
    def read_action_request(
        workspace_id: str, request_id: str, user: user_dependency
    ) -> StudioAgentActionRequestResponse:
        del workspace_id
        return StudioAgentActionRequestResponse.model_validate(
            _access().action_request(request_id, user)
        )

    @router.get(
        "/workspaces/{workspace_id}/studio-chat/target-workspaces/{target_workspace_id}/runs/{run_id}/items",
        response_model=StudioAgentRunExpansionItemsResponse,
    )
    def read_expansion_items(
        workspace_id: str,
        target_workspace_id: str,
        run_id: str,
        user: user_dependency,
        cursor: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> StudioAgentRunExpansionItemsResponse:
        del workspace_id
        return StudioAgentRunExpansionItemsResponse.model_validate(
            _access().expansion_items(target_workspace_id, run_id, user, cursor=cursor, limit=limit)
        )

    return router
