"""Studio chat SSE stream route (split from studio_chat.py, file budget).

The per-session event stream reuses the shared JobEventManager machinery on
the session's channel. The session-aware read mount checks the immutable
origin, owner, scoped-token Home binding and current Home membership.
"""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette import concurrency

from server.app.events import JobEventManager
from server.app.studio_chat.channels import studio_chat_channel
from server.app.studio_chat.service import StudioChatService


def create_studio_chat_events_router(
    service: StudioChatService,
    job_event_manager: JobEventManager | None,
) -> APIRouter:
    router = APIRouter()

    @router.get(
        "/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/events",
        response_class=StreamingResponse,
        responses={200: {"content": {"text/event-stream": {}}}},
    )
    async def session_events(
        request: Request, workspace_id: str, session_id: str
    ) -> StreamingResponse:
        if job_event_manager is None:
            raise HTTPException(status_code=503, detail="Event manager not available")
        # Synchronous DB read (pool checkout) run off the loop so a busy
        # pool cannot stall every SSE/WS heartbeat behind this lookup.
        await concurrency.run_in_threadpool(service.get_session, session_id, workspace_id)
        return await job_event_manager.connect(request, studio_chat_channel(session_id))

    return router
