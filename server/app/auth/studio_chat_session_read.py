"""Session-aware reads across an immutable origin and the current Home."""

from typing import Annotated, Any

from fastapi import Depends, Request
from fastapi.exceptions import HTTPException

from server.app.auth.dependencies import require_user
from server.app.auth.studio_agent_workspace_access import (
    current_workspace_role,
    may_read_studio_chat_session,
)


def require_studio_chat_session_read(
    request: Request,
    workspace_id: str,
    session_id: str,
    user: Annotated[dict[str, Any], Depends(require_user)],
) -> dict[str, Any]:
    db = request.app.state.job_db
    session = db.get_studio_chat_session(session_id)
    if (
        session is None
        or session["workspace_id"] != workspace_id
        or session["deleted_at"] is not None
        or (user.get("role") != "admin" and str(session["user_id"]) != str(user["id"]))
    ):
        raise HTTPException(status_code=404, detail="Chat session not found")
    if user.get("actor_scope"):
        allowed = may_read_studio_chat_session(db, session, user)
    else:
        allowed = current_workspace_role(db, workspace_id, user) is not None
    if not allowed:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return user
