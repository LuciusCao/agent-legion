"""Studio authoring admin guard and member-safe chat-session admission."""

import re
from typing import Annotated, Any

from fastapi import Depends, Request
from fastapi.exceptions import HTTPException

from server.app.auth.dependencies import get_current_user

_STUDIO_CHAT_PATH = re.compile(r"^/api/workspaces/[^/]+/studio-chat(?:/|$)")


def require_studio_authoring(
    request: Request,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    """Keep authoring admin-only; admit members only to their own chat data."""
    if user.get("role") == "admin":
        return user
    if not _STUDIO_CHAT_PATH.match(request.url.path):
        if user.get("actor_scope"):
            return user
        raise HTTPException(status_code=403, detail="Admin role required")
    session_id = request.path_params.get("session_id")
    if session_id:
        session = request.app.state.job_db.get_studio_chat_session(str(session_id))
        if (
            session is None
            or str(session["workspace_id"]) != str(request.path_params.get("workspace_id"))
            or str(session["user_id"]) != str(user["id"])
        ):
            raise HTTPException(status_code=404, detail="Chat session not found")
    return user
