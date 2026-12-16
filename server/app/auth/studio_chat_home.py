"""Current-Home authorization for full-session Studio chat mutations."""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.exceptions import HTTPException

from server.app.auth.dependencies import CurrentUser
from server.app.auth.studio_agent_workspace_access import current_workspace_role


def require_studio_chat_home_editor(request: Request, user: CurrentUser) -> dict[str, Any]:
    session_id = str(request.path_params.get("session_id") or "")
    workspace_id = str(request.path_params.get("workspace_id") or "")
    session = request.app.state.job_db.get_studio_chat_session(session_id)
    if (
        session is None
        or session["workspace_id"] != workspace_id
        or session["deleted_at"] is not None
        or (session["archived_at"] is not None and not request.url.path.endswith("/resume"))
        or (user.get("role") != "admin" and str(session["user_id"]) != str(user["id"]))
    ):
        raise HTTPException(status_code=404, detail="Chat session not found")
    role = current_workspace_role(request.app.state.job_db, str(session["home_workspace_id"]), user)
    if role is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    if role not in {"editor", "admin"}:
        raise HTTPException(status_code=403, detail="Insufficient workspace role")
    return user
