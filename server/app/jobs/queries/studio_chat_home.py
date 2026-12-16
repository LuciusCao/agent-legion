"""Durable Home-switch intent registration and claim CAS (#1636)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from server.app.jobs.queries.studio_chat_home_completion import (
    StudioChatHomeCompletionQueriesMixin,
)
from server.app.jobs.queries.studio_chat_records import _SESSION_COLUMNS, _session_record


def _home_switch_record(row: Any) -> dict[str, Any]:
    return dict(row)


class StudioChatHomeQueriesMixin(StudioChatHomeCompletionQueriesMixin):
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
        startup_attempt_id: str | None = None,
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
                if existing["status"] == "failed":
                    return {"outcome": "intent_failed"}
                return {"outcome": "replay", "session": session}

            attempt_id = startup_attempt_id or uuid4().hex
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
                    " startup_attempt_id=%s, closed_at=null, updated_at=current_timestamp"
                    " where id=%s",
                    (attempt_id, session_id),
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
                "attempt_id": attempt_id,
            }
