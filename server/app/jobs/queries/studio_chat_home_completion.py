"""Generation-owned Home completion and failure transactions (#1636)."""

from __future__ import annotations

from typing import Any

from server.app.jobs.queries.connection import ConnectionQueriesMixin
from server.app.jobs.queries.studio_chat_records import _SESSION_COLUMNS, _session_record
from server.app.services.job_errors import ForbiddenError, JobServiceError, NotFoundError

_FAILURE_DETAIL = "Home workspace switch failed; resume to retry"


def _locked_claim(conn: Any, session_id: str, intent_id: str) -> tuple[Any, Any]:
    row = conn.execute(
        f"select {_SESSION_COLUMNS}, startup_attempt_id from studio_chat_sessions"
        " where id=%s for update",
        (session_id,),
    ).fetchone()
    intent = conn.execute(
        "select * from studio_chat_home_switches where session_id=%s and intent_id=%s for update",
        (session_id, intent_id),
    ).fetchone()
    return row, intent


def _write_failure(conn: Any, session_id: str, intent_id: str) -> None:
    conn.execute(
        "update studio_chat_sessions set status='error', error_detail=%s,"
        " updated_at=current_timestamp where id=%s",
        (_FAILURE_DETAIL, session_id),
    )
    conn.execute(
        "update studio_chat_home_switches set status='failed',"
        " resolved_at=current_timestamp where session_id=%s and intent_id=%s",
        (session_id, intent_id),
    )


class StudioChatHomeCompletionQueriesMixin(ConnectionQueriesMixin):
    def complete_studio_chat_home_switch(
        self,
        session_id: str,
        intent_id: str,
        target_workspace_id: str,
        expected_generation: int,
        generation: int,
        acp_session_id: str | None,
        user_id: str,
        startup_attempt_id: str,
    ) -> dict[str, Any] | None:
        """Authorize and commit the still-owned ready generation in one transaction."""
        authorization_error: JobServiceError | None = None
        completed: dict[str, Any] | None = None
        with self.connect() as conn:
            row, intent = _locked_claim(conn, session_id, intent_id)
            if (
                row is None
                or intent is None
                or intent["status"] != "switching"
                or intent["target_workspace_id"] != target_workspace_id
                or int(intent["expected_generation"]) != expected_generation
                or int(intent["generation"]) != generation
                or row["status"] != "idle"
                or row["startup_attempt_id"] != startup_attempt_id
                or int(row["home_generation"]) != expected_generation
                or row["home_workspace_id"] != intent["from_workspace_id"]
                or row["acp_session_id"] != acp_session_id
            ):
                return None

            target = conn.execute(
                "select id from workspaces where id=%s for share", (target_workspace_id,)
            ).fetchone()
            user = conn.execute(
                "select role, disabled_at from users where id=%s for share", (user_id,)
            ).fetchone()
            role = None
            if user is not None and user["disabled_at"] is None:
                if user["role"] == "admin":
                    role = "admin"
                elif target is not None:
                    member = conn.execute(
                        "select role from workspace_members"
                        " where workspace_id=%s and user_id=%s for share",
                        (target_workspace_id, user_id),
                    ).fetchone()
                    role = str(member["role"]) if member is not None else None
            if target is None or user is None or user["disabled_at"] is not None or role is None:
                authorization_error = NotFoundError("Workspace not found")
            elif role not in {"editor", "admin"}:
                authorization_error = ForbiddenError("Insufficient workspace role")

            if authorization_error is not None:
                _write_failure(conn, session_id, intent_id)
            else:
                conn.execute(
                    "update studio_chat_sessions set home_workspace_id=%s,"
                    " home_generation=%s, updated_at=current_timestamp where id=%s",
                    (target_workspace_id, generation, session_id),
                )
                conn.execute(
                    "update studio_chat_home_switches set status='applied',"
                    " resolved_at=current_timestamp where session_id=%s and intent_id=%s",
                    (session_id, intent_id),
                )
                completed = _session_record(
                    conn.execute(
                        f"select {_SESSION_COLUMNS} from studio_chat_sessions where id=%s",
                        (session_id,),
                    ).fetchone()
                )
        if authorization_error is not None:
            raise authorization_error
        return completed

    def fail_studio_chat_home_switch(
        self,
        session_id: str,
        intent_id: str,
        from_workspace_id: str,
        expected_generation: int,
        startup_attempt_id: str,
    ) -> bool:
        """Fail only the exact uncommitted claim; applied and successor claims are read-only."""
        with self.connect() as conn:
            row, intent = _locked_claim(conn, session_id, intent_id)
            owned = (
                row is not None
                and intent is not None
                and intent["status"] == "switching"
                and intent["from_workspace_id"] == from_workspace_id
                and int(intent["expected_generation"]) == expected_generation
                and row["status"] in {"starting", "idle"}
                and row["startup_attempt_id"] == startup_attempt_id
                and row["home_workspace_id"] == from_workspace_id
                and int(row["home_generation"]) == expected_generation
            )
            if owned:
                _write_failure(conn, session_id, intent_id)
            return owned
