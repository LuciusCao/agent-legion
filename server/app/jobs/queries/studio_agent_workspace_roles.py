"""Batch workspace-role projection for studio-agent cross-workspace discovery."""

from __future__ import annotations

from typing import Any

from server.app.jobs.queries.connection import ConnectionQueriesMixin


class StudioAgentWorkspaceRoleQueriesMixin(ConnectionQueriesMixin):
    def list_studio_agent_workspace_roles(
        self, user_id: str, *, include_all: bool = False
    ) -> list[dict[str, Any]]:
        """Read every visible workspace and the user's member role in one query."""
        with self._connect_read() as conn:
            rows = conn.execute(
                """
                select w.id, w.name, m.role as member_role
                from workspaces w
                left join workspace_members m
                  on m.workspace_id=w.id and m.user_id=%s
                where %s or m.user_id is not null
                order by w.created_at, w.id
                """,
                (user_id, include_all),
            ).fetchall()
        return [dict(row) for row in rows]
