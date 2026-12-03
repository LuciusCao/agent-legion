"""Per-sender Studio chat session-list route."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from server.app.auth.dependencies import enforce_scoped_workspace_binding
from server.app.routes.studio_chat_contracts import (
    StudioChatSessionRecord,
    StudioChatSessionsResponse,
)
from server.app.studio_chat.service import StudioChatService


def create_studio_chat_session_list_router(service: StudioChatService) -> APIRouter:
    router = APIRouter()

    @router.get(
        "/workspaces/{workspace_id}/studio-chat/sessions",
        response_model=StudioChatSessionsResponse,
    )
    def list_sessions(
        workspace_id: str,
        user: Annotated[dict[str, Any], Depends(enforce_scoped_workspace_binding)],
        archived: bool = False,
    ) -> StudioChatSessionsResponse:
        sessions = [
            StudioChatSessionRecord.model_validate(row)
            for row in service.list_sessions(
                workspace_id,
                archived=archived,
                user_id=None if user.get("role") == "admin" else str(user["id"]),
            )
        ]
        return StudioChatSessionsResponse(
            sessions=sessions, retention_days=service.retention_days()
        )

    return router
