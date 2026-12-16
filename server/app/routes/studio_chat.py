"""Studio chat routes (phase 3 chunk 4): workspace-scoped ACP conversation API.

Thin HTTP shell over StudioChatService — no business logic here. Mounted via
``secured()`` so every endpoint passes ``require_workspace_access`` (viewers
read, editors write, non-members 404). Effecting endpoints additionally mount
``reject_studio_agent_scope`` (STUDIO-AGENT-001) via the ``guarded``
sub-router. The SSE stream lives in studio_chat_events.py (file budget) and
reuses the shared JobEventManager machinery on a per-session channel; list
management (rename / delete / archive) lives in studio_chat_session_manage.py.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from server.app.auth.dependencies import reject_studio_agent_scope
from server.app.auth.studio_chat_home import require_studio_chat_home_editor
from server.app.auth.workspace_access import require_workspace_access
from server.app.routes.studio_chat_authoring import create_studio_chat_authoring_router
from server.app.routes.studio_chat_config import create_studio_chat_config_router
from server.app.routes.studio_chat_context import create_studio_chat_context_router
from server.app.routes.studio_chat_contracts import (
    StudioChatAgentsResponse,
    StudioChatMessageCreateRequest,
    StudioChatMessageRecord,
    StudioChatMessageResponse,
    StudioChatPermissionAnswerRequest,
    StudioChatPermissionAnswerResponse,
    StudioChatSessionCreateRequest,
    StudioChatSessionRecord,
    StudioChatSessionResponse,
)
from server.app.routes.studio_chat_home import create_studio_chat_home_router
from server.app.routes.studio_chat_session_list import create_studio_chat_session_list_router
from server.app.routes.studio_chat_session_manage import create_studio_chat_session_manage_router
from server.app.routes.studio_chat_workspace import create_studio_chat_workspace_router
from server.app.studio_chat.service import StudioChatService


def create_studio_chat_router(service: StudioChatService) -> APIRouter:
    router = APIRouter()
    # Effecting endpoints (session lifecycle, message send, permission
    # answers) refuse studio-agent scoped tokens (STUDIO-AGENT-001): a scoped
    # token must not mint fresh tokens via create_session nor self-approve
    # its own permission prompts. Inventory reads retain origin binding;
    # session/message/SSE reads use the session-aware mount in assembly.py.
    guarded = APIRouter(dependencies=[Depends(reject_studio_agent_scope)])

    @router.get(
        "/workspaces/{workspace_id}/studio-chat/agents",
        response_model=StudioChatAgentsResponse,
    )
    def list_agents(workspace_id: str) -> StudioChatAgentsResponse:
        return StudioChatAgentsResponse.model_validate({"agents": service.list_available_agents()})

    @guarded.post(
        "/workspaces/{workspace_id}/studio-chat/sessions",
        response_model=StudioChatSessionResponse,
    )
    def create_session(
        workspace_id: str,
        payload: StudioChatSessionCreateRequest,
        user: Annotated[dict[str, Any], Depends(require_workspace_access)],
    ) -> StudioChatSessionResponse:
        session = service.create_session(workspace_id, str(user["id"]), payload.agent_id)
        if payload.title:
            session = service.rename_session(session["id"], workspace_id, payload.title)
        return StudioChatSessionResponse(session=StudioChatSessionRecord.model_validate(session))

    @guarded.delete(
        "/workspaces/{workspace_id}/studio-chat/sessions/{session_id}",
        response_model=StudioChatSessionResponse,
    )
    def close_session(workspace_id: str, session_id: str) -> StudioChatSessionResponse:
        session = service.close_session(session_id, workspace_id)
        return StudioChatSessionResponse(session=StudioChatSessionRecord.model_validate(session))

    @guarded.post(
        "/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/resume",
        response_model=StudioChatSessionResponse,
    )
    def resume_session(
        workspace_id: str,
        session_id: str,
        user: Annotated[dict[str, Any], Depends(require_studio_chat_home_editor)],
    ) -> StudioChatSessionResponse:
        session = service.resume_session(session_id, workspace_id, str(user["id"]))
        return StudioChatSessionResponse(session=StudioChatSessionRecord.model_validate(session))

    @guarded.post(
        "/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/messages",
        response_model=StudioChatMessageResponse,
    )
    def send_message(
        workspace_id: str,
        session_id: str,
        payload: StudioChatMessageCreateRequest,
        user: Annotated[dict[str, Any], Depends(require_studio_chat_home_editor)],
    ) -> StudioChatMessageResponse:
        # user_id rides along so a send-path auto-resume (#1121) mints the fresh
        # run token for the CURRENT sender — the session creator may be disabled.
        message = service.send_message(
            session_id, workspace_id, payload.text, user_id=str(user["id"])
        )
        return StudioChatMessageResponse(message=StudioChatMessageRecord.model_validate(message))

    @guarded.post(
        "/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/cancel",
        response_model=StudioChatSessionResponse,
    )
    def cancel_turn(workspace_id: str, session_id: str) -> StudioChatSessionResponse:
        session = service.cancel(session_id, workspace_id)
        return StudioChatSessionResponse(session=StudioChatSessionRecord.model_validate(session))

    @guarded.post(
        "/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/permissions/{request_id}",
        response_model=StudioChatPermissionAnswerResponse,
    )
    def answer_permission(
        workspace_id: str,
        session_id: str,
        request_id: str,
        payload: StudioChatPermissionAnswerRequest,
        user: Annotated[dict[str, Any], Depends(require_workspace_access)],
    ) -> StudioChatPermissionAnswerResponse:
        if not payload.deny and not payload.option_id:
            raise HTTPException(status_code=422, detail="option_id is required unless deny=true")
        if user.get("role") != "admin" and not payload.deny:
            raise HTTPException(status_code=403, detail="Insufficient workspace role")
        service.respond_permission(
            session_id,
            workspace_id,
            request_id,
            option_id=payload.option_id,
            deny=payload.deny,
        )
        return StudioChatPermissionAnswerResponse(resolved=request_id)

    # Order matters: the config router's fixed permissions/allow-all path
    # must register before guarded's permissions/{request_id} template, or
    # FastAPI would swallow the toggle as request_id="allow-all" (pinned by
    # test_allow_all_route_registers_before_permission_answer).
    router.include_router(create_studio_chat_session_list_router(service))
    router.include_router(create_studio_chat_workspace_router(service))
    router.include_router(create_studio_chat_authoring_router(service))
    router.include_router(create_studio_chat_config_router(service))
    router.include_router(create_studio_chat_context_router(service))
    router.include_router(create_studio_chat_session_manage_router(service))
    router.include_router(create_studio_chat_home_router(service))
    router.include_router(guarded)
    return router
