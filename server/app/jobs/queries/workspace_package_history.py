from __future__ import annotations

from datetime import datetime
from typing import Any

from server.app.jobs.queries.workspace_package_items import WorkspacePackageItemQueriesMixin
from server.app.services.package_identity import package_id_query

_MAX_BIGINT = (1 << 63) - 1


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class WorkspacePackageHistoryQueriesMixin(WorkspacePackageItemQueriesMixin):
    def list_workspace_package_history(
        self,
        workspace_id: str,
        *,
        limit: int,
        q: str = "",
        cursor: tuple[datetime, int] | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        clauses = ["workspace_id=%s", "tombstoned_at is null"]
        params: list[Any] = [workspace_id]
        exact_id = package_id_query(q)
        if exact_id is not None:
            if exact_id > _MAX_BIGINT:
                return [], False
            clauses.append("id=%s")
            params.append(exact_id)
        elif q:
            clauses.append("name like %s escape '\\'")
            params.append(f"%{_escape_like(q)}%")
        if cursor is not None:
            created_at, package_id = cursor
            clauses.append("(created_at<%s or (created_at=%s and id<%s))")
            params.extend([created_at, created_at, package_id])
        params.append(limit + 1)
        with self._connect_read() as conn:
            rows = conn.execute(
                f"""
                select * from workspace_packages
                where {" and ".join(clauses)}
                order by created_at desc, id desc
                limit %s
                """,
                tuple(params),
            ).fetchall()
        page = [dict(row) for row in rows[:limit]]
        return page, len(rows) > limit

    def update_workspace_package(
        self,
        workspace_id: str,
        package_id: int,
        *,
        name: str | None = None,
        locked: int | None = None,
    ) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                update workspace_packages
                set name=coalesce(%s, name), locked=coalesce(%s, locked),
                    updated_at=current_timestamp
                where workspace_id=%s and id=%s and tombstoned_at is null
                returning *
                """,
                (name, locked, workspace_id, package_id),
            ).fetchone()
        return dict(row) if row is not None else None
