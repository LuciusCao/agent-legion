"""Shared compensation after a Studio runtime startup failure."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from server.app.jobs import JobQueries
from server.app.studio_chat.runtime import SessionRuntime
from server.app.studio_chat.teardown import (
    fail_runtime_start,
    revoke_minted_token_quietly,
    teardown_runtime,
)

logger = logging.getLogger(__name__)


def cleanup_failed_start(
    db: JobQueries,
    runtimes: dict[str, SessionRuntime],
    runtimes_lock: threading.Lock,
    session_id: str,
    runtime: SessionRuntime | None,
    token: str | None,
    detail: str,
    failure_guard: Callable[[str], None],
) -> None:
    try:
        try:
            fail_runtime_start(db, session_id, detail, failure_guard)
        except Exception:
            # #204 broad-except audit: compensation can fail after commit or
            # lose its DB connection. Log it and preserve the startup exception;
            # the runtime/token must still be settled below for later recovery.
            logger.warning("studio startup compensation failed for %s", session_id, exc_info=True)
    finally:
        try:
            if runtime is None:
                if token is not None:
                    revoke_minted_token_quietly(db, token, session_id)
            else:
                # expected pins this attempt's runtime and cannot pop a successor.
                teardown_runtime(db, runtimes, runtimes_lock, session_id, runtime, expected=runtime)
        except Exception:
            # #204 broad-except audit: preserve the startup exception while
            # retaining cleanup root cause; revoke independently if close failed.
            logger.warning(
                "studio startup resource cleanup failed for %s", session_id, exc_info=True
            )
            if runtime is not None:
                revoke_minted_token_quietly(db, runtime.token, session_id)
