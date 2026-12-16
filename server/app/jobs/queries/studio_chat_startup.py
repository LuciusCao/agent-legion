"""Internal startup-attempt reads and failure CAS; never part of session DTOs."""

from typing import Any

from server.app.jobs.queries.connection import ConnectionQueriesMixin


class StudioChatStartupQueriesMixin(ConnectionQueriesMixin):
    def get_studio_chat_startup_state(self, session_id: str) -> dict[str, Any] | None:
        with self._connect_read() as conn:
            row = conn.execute(
                "select id, startup_attempt_id, status, error_detail,"
                " deleted_at, archived_at from studio_chat_sessions where id=%s",
                (session_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def fail_studio_chat_startup(
        self, session_id: str, startup_attempt_id: str, detail: str
    ) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "update studio_chat_sessions set status='error', error_detail=%s,"
                " updated_at=current_timestamp"
                " where id=%s and startup_attempt_id=%s and status <> 'closed'"
                " and deleted_at is null and archived_at is null returning id",
                (detail[:500], session_id, startup_attempt_id),
            ).fetchone()
        return row is not None
