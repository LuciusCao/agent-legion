"""Resume claim for studio chat sessions (closed/error -> starting).

Split from studio_chat.py (file budget). The resume claim shares the session
creation cap's advisory lock (_CAP_LOCK_KEY, defined here and imported by
studio_chat.py) so a resume spawning a fresh agent subprocess cannot race
concurrent creators past the active-session cap.
"""

from __future__ import annotations

from uuid import uuid4

from server.app.jobs.queries.studio_chat_pagination import StudioChatPaginationQueriesMixin
from server.app.jobs.queries.studio_chat_resume_claims import (
    _CLAIM_FROM_CLOSED_ERROR,
    _CLAIM_FROM_IDLE_ERROR,
)

# Advisory-lock key serializing session creation AND resume against the
# active cap (studio_chat.py imports it for the creation path).
_CAP_LOCK_KEY = "studio_chat_session_cap"


class StudioChatResumeQueriesMixin(StudioChatPaginationQueriesMixin):
    """Atomic resume claim for studio_chat_sessions (from-statuses -> starting)."""

    def claim_studio_chat_resume(
        self,
        session_id: str,
        *,
        max_active: int,
        from_statuses: tuple[str, ...] = ("closed", "error"),
        startup_attempt_id: str | None = None,
    ) -> bool:
        """Move a from-statuses row -> starting under the cap advisory lock.

        The active-count predicate rides the same UPDATE (one statement, one
        transaction, the creation cap's advisory lock held), so concurrent
        creators and resumers cannot all observe a below-cap count and each
        spawn a subprocess; the idle/error variant's count excludes the
        claimed row itself (already counted while idle, adversarial P1-1).
        False means the session left a resumable state OR the cap is hit; the
        caller re-reads the row to tell them apart.
        """
        attempt_id = startup_attempt_id or uuid4().hex
        params: tuple[str | int, ...]
        if from_statuses == ("idle", "error"):
            sql, params = _CLAIM_FROM_IDLE_ERROR, (attempt_id, session_id, session_id, max_active)
        elif from_statuses == ("closed", "error"):
            sql, params = _CLAIM_FROM_CLOSED_ERROR, (attempt_id, session_id, max_active)
        else:
            raise ValueError(f"unknown from_statuses: {from_statuses!r}")
        with self.connect() as conn:
            conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (_CAP_LOCK_KEY,))
            row = conn.execute(sql, params).fetchone()
        return row is not None
