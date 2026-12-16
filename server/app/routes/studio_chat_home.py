"""Focused full-session route for a confirmed Studio chat Home switch."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from server.app.auth.dependencies import reject_studio_agent_scope
from server.app.routes.studio_chat_contracts import (
    StudioChatHomeSwitchRequest,
    StudioChatSessionRecord,
    StudioChatSessionResponse,
)
from server.app.studio_chat.home_failure import HomeSwitchIntentFailedError
from server.app.studio_chat.service import StudioChatService


def create_studio_chat_home_router(service: StudioChatService) -> APIRouter:
    router = APIRouter(dependencies=[Depends(reject_studio_agent_scope)])

    @router.post(
        "/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/home",
        response_model=StudioChatSessionResponse,
    )
    def switch_home(
        workspace_id: str,
        session_id: str,
        payload: StudioChatHomeSwitchRequest,
        user: Annotated[dict[str, Any], Depends(reject_studio_agent_scope)],
    ) -> StudioChatSessionResponse:
        try:
            session = service.switch_home(
                session_id,
                workspace_id,
                user,
                payload.target_workspace_id,
                payload.expected_generation,
                payload.intent_id,
            )
        except HomeSwitchIntentFailedError as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "home_switch_intent_failed", "message": str(exc)},
            ) from exc
        return StudioChatSessionResponse(session=StudioChatSessionRecord.model_validate(session))

    return router
