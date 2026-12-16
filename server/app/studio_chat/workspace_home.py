"""Resolve the current Home of an owned, route-anchored chat session."""

from __future__ import annotations

from typing import Any

from server.app.services.job_errors import NotFoundError


def resolve_workspace_home(
    job_db: Any, workspace_id: str, user: dict[str, Any], session_id: str | None
) -> str:
    if session_id is None:
        return workspace_id
    session = job_db.get_studio_chat_session(session_id)
    if (
        session is None
        or session["workspace_id"] != workspace_id
        or session["deleted_at"] is not None
        or session["archived_at"] is not None
        or (user.get("role") != "admin" and str(session["user_id"]) != str(user["id"]))
    ):
        raise NotFoundError("Chat session not found")
    return str(session["home_workspace_id"])
