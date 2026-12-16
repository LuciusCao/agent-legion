"""Session reads authorized by immutable origin, owner and current Home."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from server.app.auth.studio_authoring import require_studio_authoring
from server.app.auth.studio_chat_session_read import require_studio_chat_session_read
from server.app.events import JobEventManager
from server.app.routes.studio_chat_contracts import (
    StudioChatMessageRecord,
    StudioChatMessagesResponse,
    StudioChatSessionRecord,
    StudioChatSessionResponse,
)
from server.app.routes.studio_chat_events import create_studio_chat_events_router
from server.app.routes.studio_chat_message_read import create_studio_chat_message_read_router
from server.app.studio_chat.service import StudioChatService


def create_studio_chat_session_read_router(
    service: StudioChatService,
    job_event_manager: JobEventManager | None = None,
) -> APIRouter:
    router = APIRouter()

    @router.get(
        "/workspaces/{workspace_id}/studio-chat/sessions/{session_id}",
        response_model=StudioChatSessionResponse,
    )
    def get_session(workspace_id: str, session_id: str) -> StudioChatSessionResponse:
        session = service.get_session(session_id, workspace_id)
        return StudioChatSessionResponse(session=StudioChatSessionRecord.model_validate(session))

    @router.get(
        "/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/messages",
        response_model=StudioChatMessagesResponse,
    )
    def list_messages(
        workspace_id: str,
        session_id: str,
        after_seq: Annotated[int, Query(ge=0)] = 0,
        before_seq: Annotated[int | None, Query(ge=1)] = None,
    ) -> StudioChatMessagesResponse:
        if before_seq is not None and after_seq:
            raise HTTPException(
                status_code=422, detail="after_seq and before_seq are mutually exclusive"
            )
        messages, has_more = service.list_messages_page(
            session_id, workspace_id, after_seq=after_seq, before_seq=before_seq
        )
        return StudioChatMessagesResponse(
            messages=[StudioChatMessageRecord.model_validate(row) for row in messages],
            has_more=has_more,
        )

    router.include_router(create_studio_chat_events_router(service, job_event_manager))
    router.include_router(create_studio_chat_message_read_router(service))
    return router


def mount_studio_chat_session_reads(
    router: APIRouter,
    service: StudioChatService,
    job_event_manager: JobEventManager | None,
) -> None:
    router.include_router(
        create_studio_chat_session_read_router(service, job_event_manager),
        dependencies=[
            Depends(require_studio_chat_session_read),
            Depends(require_studio_authoring),
        ],
    )
