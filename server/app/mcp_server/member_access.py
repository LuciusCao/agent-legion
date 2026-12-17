"""Member restrictions for MCP calls and transport-independent local staging."""

from __future__ import annotations

import json
from typing import Any

import anyio
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from server.app.mcp_server.target_audit import (
    _HOME_TOOL_NAMES,
    _MEMBER_AUTHORING_TOOLS,
    _TARGET_READ_TOOL_NAMES,
    _TARGET_REQUEST_TOOL_NAMES,
    _TARGET_TOOL_NAMES,
    record_target_denied,
    record_target_home,
    target_request_audit,
)
from server.app.services.input_validation import has_control_characters, is_utf8_encodable

_MEMBER_READ_TOOLS = _HOME_TOOL_NAMES.difference(_MEMBER_AUTHORING_TOOLS)
_LOCAL_STAGING_ARGUMENTS = frozenset({"output_path", "files_path"})
LOCAL_STAGING_MEMBER_ERROR = "Local staging is unavailable to workspace members"


async def authorize_local_staging(client: Any) -> None:
    """Require the token's freshly resolved, current global admin role."""
    response = await client.call("GET", "/auth/me", api_prefix="/api")
    try:
        payload = json.loads(response)
    except ValueError:
        payload = None
    user = payload.get("user") if isinstance(payload, dict) else None
    if not isinstance(user, dict) or user.get("role") != "admin":
        raise PermissionError(LOCAL_STAGING_MEMBER_ERROR)


def member_tool_call_error(
    job_db: Any,
    user: dict[str, Any],
    session_id: str | None,
    payload: dict[str, Any],
) -> tuple[int, str] | None:
    """Authorize one tools/call before any tool function or local file runs."""
    if user.get("role") == "admin":
        return None
    if payload.get("method") != "tools/call":
        return None
    workspace_id = str(user.get("scoped_workspace_id") or "")
    if session_id:
        session = job_db.get_studio_chat_session(session_id)
        if session is None or str(session["user_id"]) != str(user["id"]):
            return 404, "Chat session not found"
        if workspace_id and str(session["home_workspace_id"]) != workspace_id:
            return 404, "Chat session not found"
        workspace_id = str(session["home_workspace_id"])
    if not workspace_id:
        return 403, "Studio member tool access requires a workspace binding"
    record_target_home(workspace_id)
    role = job_db.get_workspace_role(workspace_id, str(user["id"]))
    if role is None:
        return 404, "Workspace not found"
    params = payload.get("params")
    name = str(params.get("name") or "") if isinstance(params, dict) else ""
    arguments = params.get("arguments") if isinstance(params, dict) else None
    if name in _TARGET_TOOL_NAMES:
        target = arguments.get("target_workspace_id") if isinstance(arguments, dict) else None
        if not isinstance(target, str) or not target.strip():
            return 403, "Explicit target workspace is required"
        if has_control_characters(target) or not is_utf8_encodable(target):
            return 404, "Workspace not found"
        target_role = job_db.get_workspace_role(target, str(user["id"]))
        if target_role is None:
            return 404, "Workspace not found"
        allowed = (
            _TARGET_READ_TOOL_NAMES
            if target_role == "viewer"
            else _TARGET_READ_TOOL_NAMES | _TARGET_REQUEST_TOOL_NAMES
        )
    elif name in _HOME_TOOL_NAMES:
        allowed = _MEMBER_READ_TOOLS
    else:
        return 403, "Insufficient workspace role"
    if name not in allowed:
        return 403, "Insufficient workspace role"
    if isinstance(arguments, dict) and any(
        arguments.get(key) is not None for key in _LOCAL_STAGING_ARGUMENTS
    ):
        return 403, LOCAL_STAGING_MEMBER_ERROR
    return None


async def buffered_receive(receive: Receive) -> tuple[bytes, Receive]:
    body = b""
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return body, receive
        body += message.get("body", b"")
        if not message.get("more_body"):
            break
    sent = False

    async def replay() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return body, replay


async def send_member_json_error(send: Send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail, "code": "studio_agent_member_forbidden"}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def handle_member_request(
    app: ASGIApp,
    job_db: Any,
    scope: Scope,
    receive: Receive,
    send: Send,
    user: dict[str, Any],
    session_id: str | None,
) -> None:
    request_body, replay = await buffered_receive(receive)
    try:
        payload = json.loads(request_body or b"{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        payload = None
    with target_request_audit(payload, user, scope) as target_is_valid:
        error = None
        if target_is_valid is False and user.get("role") == "admin":
            error = 404, "Workspace not found"
        elif (
            isinstance(payload, dict)
            and user.get("role") != "admin"
            and payload.get("method") == "tools/call"
        ):
            error = await anyio.to_thread.run_sync(
                member_tool_call_error, job_db, user, session_id, payload
            )
        if error is not None:
            record_target_denied(error[0])
            await send_member_json_error(send, *error)
            return
        await app(scope, replay, send)
