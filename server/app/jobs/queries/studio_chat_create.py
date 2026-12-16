"""Studio chat session INSERT with capacity and startup-attempt identity."""

from uuid import uuid4

from server.app.jobs.queries.connection import ConnectionQueriesMixin
from server.app.jobs.queries.studio_chat_resume import _CAP_LOCK_KEY


class StudioChatCreateQueriesMixin(ConnectionQueriesMixin):
    def create_studio_chat_session(
        self,
        workspace_id: str,
        user_id: str,
        agent_id: str,
        *,
        max_active: int | None = None,
        startup_attempt_id: str | None = None,
    ) -> str | None:
        """Insert a session row; with ``max_active``, None when the cap is hit."""
        session_id = uuid4().hex
        startup_attempt_id = startup_attempt_id or uuid4().hex
        with self.connect() as conn:
            if max_active is not None:
                conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (_CAP_LOCK_KEY,))
                row = conn.execute(
                    "select count(*) as n from studio_chat_sessions"
                    " where status in ('starting', 'idle', 'running', 'awaiting_permission')"
                ).fetchone()
                if row is not None and int(row["n"]) >= max_active:
                    return None
            conn.execute(
                "insert into studio_chat_sessions("
                " id, workspace_id, home_workspace_id, user_id, agent_id, startup_attempt_id)"
                " values (%s, %s, %s, %s, %s, %s)",
                (session_id, workspace_id, workspace_id, user_id, agent_id, startup_attempt_id),
            )
        return session_id
