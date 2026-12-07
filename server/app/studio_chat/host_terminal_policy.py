"""Current-role authorization for ACP host terminal creation (#1600)."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def studio_host_terminal_allowed(connect_source: Any, session_id: str) -> bool:
    """Allow host terminals only for a currently admin-owned Studio session."""
    try:
        session = connect_source.get_studio_chat_session(str(session_id))
        owner = (
            connect_source.get_user(str(session.get("user_id") or ""))
            if session is not None
            else None
        )
        return owner is not None and owner.get("role") == "admin"
    except Exception as exc:
        # #204 broad-except audit: session/role resolution has one security-safe
        # outcome for every database or programming failure. The ACP error stays
        # fixed; only the exception class is logged, never connection details or
        # other potentially secret-bearing exception text.
        logger.warning(
            "studio chat host terminal role lookup failed (%s); refusing",
            type(exc).__name__,
        )
        return False
