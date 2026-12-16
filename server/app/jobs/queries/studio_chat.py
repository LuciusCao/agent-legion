"""Persistence for studio chat sessions (schema v43, phase 3 chunk 4).

Message CRUD lives in studio_chat_messages.py, the resume claim in
studio_chat_resume.py, the delete/archive stamps in studio_chat_visibility.py and
the retention purge (#1041) in studio_chat_retention.py (file budget splits); this mixin inherits them so the composed JobQueries
surface is unchanged.
"""

from __future__ import annotations

import json
from typing import Any

from server.app.jobs.queries.studio_chat_create import StudioChatCreateQueriesMixin
from server.app.jobs.queries.studio_chat_home import StudioChatHomeQueriesMixin
from server.app.jobs.queries.studio_chat_records import _SESSION_COLUMNS, _session_record
from server.app.jobs.queries.studio_chat_resume import StudioChatResumeQueriesMixin
from server.app.jobs.queries.studio_chat_retention import StudioChatRetentionQueriesMixin
from server.app.jobs.queries.studio_chat_startup import StudioChatStartupQueriesMixin
from server.app.jobs.queries.studio_chat_visibility import StudioChatVisibilityQueriesMixin


def _build_session_updates(fields: dict[str, Any]) -> dict[str, Any]:
    """Whitelist + serialize caller-supplied session fields for UPDATE."""
    allowed = {
        "title",
        "status",
        "acp_session_id",
        "allow_all_permissions",
        "mcp_status",
        "selected_node_key",
        "draft_yaml",
        "compacting",
        "error_detail",
        "closed_at",
    }
    updates: dict[str, Any] = {}
    for key, value in fields.items():
        if key == "capability_snapshot":
            updates["capability_snapshot_json"] = json.dumps(value)
        elif key in ("session_modes", "config_options", "usage"):
            # None stays NULL (agent does not advertise); anything else is
            # serialized JSON (#368).
            updates[f"{key}_json"] = json.dumps(value) if value is not None else None
        elif key in allowed:
            updates[key] = value
        else:
            raise ValueError(f"unsupported studio chat session field: {key}")
    return updates


class StudioChatQueriesMixin(
    StudioChatCreateQueriesMixin,
    StudioChatHomeQueriesMixin,
    StudioChatResumeQueriesMixin,
    StudioChatStartupQueriesMixin,
    StudioChatVisibilityQueriesMixin,
    StudioChatRetentionQueriesMixin,
):
    """CRUD for studio_chat_sessions (messages/resume/visibility stamps via
    inherited mixins)."""

    def list_zombie_studio_chat_sessions(self, *, hidden: bool = False) -> list[dict[str, Any]]:
        """Visible or hidden rows whose persisted state may need reconciliation."""
        visibility = "deleted_at is null and archived_at is null"
        if hidden:
            visibility = "deleted_at is not null or archived_at is not null"
        with self._connect_read() as conn:
            rows = conn.execute(
                f"select {_SESSION_COLUMNS} from studio_chat_sessions"
                f" where status in ('starting','idle','running','awaiting_permission','error') and ({visibility}) order by id"
            ).fetchall()
        return [_session_record(row) for row in rows]

    def get_studio_chat_session(self, session_id: str) -> dict[str, Any] | None:
        with self._connect_read() as conn:
            row = conn.execute(
                f"select {_SESSION_COLUMNS} from studio_chat_sessions where id=%s", (session_id,)
            ).fetchone()
        return _session_record(row) if row is not None else None

    def list_studio_chat_sessions(
        self, workspace_id: str, *, archived: bool = False
    ) -> list[dict[str, Any]]:
        """Non-deleted sessions; ``archived`` picks the archive view (#924,
        v90) instead of the default list, which hides archived rows."""
        with self._connect_read() as conn:
            rows = conn.execute(
                f"select {_SESSION_COLUMNS} from studio_chat_sessions"
                " where workspace_id=%s and deleted_at is null and (archived_at is not null)=%s"
                " order by created_at desc, id desc",
                (workspace_id, archived),
            ).fetchall()
        return [_session_record(row) for row in rows]

    def clear_studio_chat_compacting_if_set(self, session_id: str) -> bool:
        """Conditional compacting clear (#694 review R3-P2): only fires when
        the row still says the window is open, so a stale self-clear timer
        can never clobber a newer window's flag. Returns whether it fired."""
        with self.connect() as conn:
            row = conn.execute(
                "update studio_chat_sessions set compacting=false, updated_at=current_timestamp where id=%s and compacting=true returning id",
                (session_id,),
            ).fetchone()
        return row is not None

    def update_studio_chat_session(self, session_id: str, **fields: Any) -> None:
        """Update whitelisted session columns; capability_snapshot is serialized here."""
        updates = _build_session_updates(fields)
        if not updates:
            return
        assignments = ", ".join(f"{key}=%s" for key in updates)
        with self.connect() as conn:
            conn.execute(
                f"update studio_chat_sessions set {assignments}, updated_at=current_timestamp where id=%s",
                (*updates.values(), session_id),
            )

    def update_studio_chat_session_if(
        self,
        session_id: str,
        *,
        status_in: tuple[str, ...] | None = None,
        status_not_in: tuple[str, ...] | None = None,
        error_detail_is: str | None = None,
        visible_only: bool | str = False,
        archived_at_is: Any = None,
        startup_attempt_id: str | None = None,
        **fields: Any,
    ) -> bool:
        """Guarded update: apply only while the current status matches (#158).

        The status predicate rides the same UPDATE (atomic check-and-set), so
        a concurrent close/error transition landing between a caller's read
        and this write cannot be overwritten back to a live state.
        ``error_detail_is`` additionally pins the current ``error_detail``
        (e.g. undoing only one's own error stamp, not a later real failure).
        ``visible_only`` also requires deleted_at/archived_at to be null inside
        the same UPDATE, closing read-then-hide races for startup reconciliation;
        ``visible_only="hidden"`` instead requires either stamp, while
        ``archived_at_is`` pins the archived snapshot to reject unarchive races.
        Returns True when a row was actually updated.
        """
        updates = _build_session_updates(fields)
        if not updates:
            return False
        assignments = ", ".join(f"{key}=%s" for key in updates)
        clauses = ["id=%s"]
        params: list[Any] = [*updates.values(), session_id]
        if status_in:
            placeholders = ",".join("%s" for _ in status_in)
            clauses.append(f"status in ({placeholders})")
            params.extend(status_in)
        if status_not_in:
            placeholders = ",".join("%s" for _ in status_not_in)
            clauses.append(f"status not in ({placeholders})")
            params.extend(status_not_in)
        clauses.extend(("error_detail=%s",) if error_detail_is is not None else ())
        params.extend((error_detail_is,) if error_detail_is is not None else ())
        if visible_only == "hidden":
            clauses.append("(deleted_at is not null or archived_at is not null)")
        elif visible_only:
            clauses.append("deleted_at is null and archived_at is null")
        clauses.extend(("archived_at=%s",) if archived_at_is is not None else ())
        params.extend((archived_at_is,) if archived_at_is is not None else ())
        if startup_attempt_id is not None:
            clauses.append("startup_attempt_id=%s")
            params.append(startup_attempt_id)
        with self.connect() as conn:
            row = conn.execute(
                f"update studio_chat_sessions set {assignments}, updated_at=current_timestamp where {' and '.join(clauses)} returning id",
                tuple(params),
            ).fetchone()
        return row is not None

    def claim_studio_chat_turn(self, session_id: str) -> bool:
        """Atomically move a session idle -> running; False when not idle.

        The check-and-set happens in one UPDATE so two concurrent senders
        cannot both observe "idle" and start duplicate turns.
        """
        with self.connect() as conn:
            row = conn.execute(
                "update studio_chat_sessions set status='running', updated_at=current_timestamp where id=%s and status='idle' returning id",
                (session_id,),
            ).fetchone()
        return row is not None
