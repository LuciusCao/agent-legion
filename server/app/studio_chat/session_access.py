"""Per-sender Studio chat read projections and service settings access."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from server.app.jobs import JobQueries
    from server.app.settings import Settings
    from server.app.studio_chat.service import StudioChatService


class _SessionService(Protocol):
    @property
    def db(self) -> JobQueries: ...


def studio_chat_settings(service: StudioChatService) -> Settings:
    return service._settings


class StudioChatSessionAccessMixin:
    def list_sessions(
        self: _SessionService,
        workspace_id: str,
        *,
        archived: bool = False,
        user_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return list_sessions(self, workspace_id, archived=archived, user_id=user_id)


def list_sessions(
    service: _SessionService,
    workspace_id: str,
    *,
    archived: bool,
    user_id: str | None,
) -> list[dict[str, Any]]:
    rows = service.db.list_studio_chat_sessions(workspace_id, archived=archived)
    if user_id is None:
        return rows
    return [row for row in rows if str(row["user_id"]) == user_id]
