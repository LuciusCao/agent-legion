"""Current-user workspace authorization for Studio Agent resource reads."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.app.auth.scope_binding import scoped_binding_mismatch

if TYPE_CHECKING:
    from server.app.jobs import JobQueries


def current_workspace_role(
    job_db: JobQueries, workspace_id: str, user: dict[str, Any]
) -> str | None:
    """Resolve the user's effective role now, without caching it in a token."""
    if user.get("role") == "admin":
        return "admin"
    return job_db.get_workspace_role(str(workspace_id), str(user["id"]))


def may_read_studio_agent_workspace(
    job_db: JobQueries, workspace_id: str, user: dict[str, Any]
) -> bool:
    """Keep home binding, then require current admin/membership on every read.

    Callers map False to their resource-specific 404 so foreign, revoked and
    unknown resource ids stay indistinguishable.
    """
    if scoped_binding_mismatch(user, workspace_id):
        return False
    return current_workspace_role(job_db, workspace_id, user) is not None


def may_read_studio_chat_session(
    job_db: JobQueries, session: dict[str, Any], user: dict[str, Any]
) -> bool:
    """Require current membership, then admin or the session's current sender."""
    if not may_read_studio_agent_workspace(job_db, str(session["home_workspace_id"]), user):
        return False
    return user.get("role") == "admin" or str(session["user_id"]) == str(user["id"])
