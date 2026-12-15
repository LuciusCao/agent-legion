"""Durable Home-switch intent, CAS and completion queries (#1636)."""

from __future__ import annotations

from typing import Any

from server.app.jobs.queries.connection import ConnectionQueriesMixin
from server.app.jobs.queries.studio_chat_records import _SESSION_COLUMNS, _session_record


def _home_switch_record(row: Any) -> dict[str, Any]:
    return dict(row)


class StudioChatHomeQueriesMixin(ConnectionQueriesMixin):
    def get_studio_chat_home_switch(self, session_id: str, intent_id: str) -> dict[str, Any] | None:
        with self._connect_read() as conn:
            row = conn.execute(
                "select * from studio_chat_home_switches where session_id=%s and intent_id=%s",
                (session_id, intent_id),
            ).fetchone()
        return _home_switch_record(row) if row is not None else None

    def claim_studio_chat_home_switch(
        self,
        session_id: str,
        workspace_id: str,
        intent_id: str,
        target_workspace_id: str,
        expected_generation: int,
    ) -> dict[str, Any]:
        """Serialize one session's intents; replay never reapplies an old migration."""
        with self.connect() as conn:
            row = conn.execute(
                f"select {_SESSION_COLUMNS} from studio_chat_sessions where id=%s for update",
                (session_id,),
            ).fetchone()
            if (
                row is None
                or row["workspace_id"] != workspace_id
                or row["deleted_at"] is not None
                or row["archived_at"] is not None
            ):
                return {"outcome": "not_found"}
            session = _session_record(row)
            existing = conn.execute(
                "select * from studio_chat_home_switches where session_id=%s and intent_id=%s",
                (session_id, intent_id),
            ).fetchone()
            if existing is not None:
                if (
                    existing["target_workspace_id"] != target_workspace_id
                    or int(existing["expected_generation"]) != expected_generation
                ):
                    return {"outcome": "intent_conflict"}
                return {"outcome": "replay", "session": session}

            current_generation = int(session["home_generation"])
            current_home = str(session["home_workspace_id"])
            if current_generation != expected_generation:
                return {"outcome": "generation_conflict"}
            if current_home != target_workspace_id and session["status"] != "idle":
                return {"outcome": "busy", "status": session["status"]}
            generation = (
                current_generation + 1
                if current_home != target_workspace_id
                else current_generation
            )
            applied = current_home == target_workspace_id
            conn.execute(
                "insert into studio_chat_home_switches("
                " session_id, intent_id, from_workspace_id, target_workspace_id,"
                " expected_generation, generation, status, resolved_at)"
                " values (%s, %s, %s, %s, %s, %s, %s,"
                " case when %s then current_timestamp else null end)",
                (
                    session_id,
                    intent_id,
                    current_home,
                    target_workspace_id,
                    expected_generation,
                    generation,
                    "applied" if applied else "switching",
                    applied,
                ),
            )
            if not applied:
                conn.execute(
                    "update studio_chat_sessions set status='starting', error_detail='',"
                    " closed_at=null, updated_at=current_timestamp where id=%s",
                    (session_id,),
                )
                session = _session_record(
                    conn.execute(
                        f"select {_SESSION_COLUMNS} from studio_chat_sessions where id=%s",
                        (session_id,),
                    ).fetchone()
                )
            return {
                "outcome": "noop" if applied else "claimed",
                "session": session,
                "generation": generation,
                "from_workspace_id": current_home,
            }

    def complete_studio_chat_home_switch(
        self,
        session_id: str,
        intent_id: str,
        target_workspace_id: str,
        expected_generation: int,
        generation: int,
        acp_session_id: str | None,
    ) -> dict[str, Any] | None:
        """Commit Home only for the ready ACP session and the still-claimed generation."""
        with self.connect() as conn:
            row = conn.execute(
                f"select {_SESSION_COLUMNS} from studio_chat_sessions where id=%s for update",
                (session_id,),
            ).fetchone()
            intent = conn.execute(
                "select * from studio_chat_home_switches"
                " where session_id=%s and intent_id=%s for update",
                (session_id, intent_id),
            ).fetchone()
            if (
                row is None
                or intent is None
                or intent["status"] != "switching"
                or intent["target_workspace_id"] != target_workspace_id
                or int(intent["expected_generation"]) != expected_generation
                or int(intent["generation"]) != generation
                or row["status"] != "idle"
                or int(row["home_generation"]) != expected_generation
                or row["home_workspace_id"] != intent["from_workspace_id"]
                or row["acp_session_id"] != acp_session_id
            ):
                return None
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
            row = conn.execute(
                f"select {_SESSION_COLUMNS} from studio_chat_sessions where id=%s",
                (session_id,),
            ).fetchone()
        return _session_record(row)

    def fail_studio_chat_home_switch(self, session_id: str, intent_id: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "update studio_chat_home_switches set status='failed',"
                " resolved_at=current_timestamp"
                " where session_id=%s and intent_id=%s and status='switching'",
                (session_id, intent_id),
            )
