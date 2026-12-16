"""Shared compensation after a Studio runtime startup failure."""

from __future__ import annotations

import threading
from collections.abc import Callable

from server.app.jobs import JobQueries
from server.app.studio_chat.runtime import SessionRuntime
from server.app.studio_chat.teardown import (
    fail_runtime_start,
    revoke_minted_token_quietly,
    teardown_runtime,
)


def cleanup_failed_start(
    db: JobQueries,
    runtimes: dict[str, SessionRuntime],
    runtimes_lock: threading.Lock,
    session_id: str,
    runtime: SessionRuntime | None,
    token: str | None,
    detail: str,
    failure_guard: Callable[[], None] | None,
) -> None:
    fail_runtime_start(db, session_id, detail, failure_guard)
    if runtime is None:
        # The handle never materialized, but a minted token must not leak.
        if token is not None:
            revoke_minted_token_quietly(db, token, session_id)
        return
    # expected pins this attempt's own runtime: a fenced runtime must not pop
    # whatever successor the registry holds.
    teardown_runtime(db, runtimes, runtimes_lock, session_id, runtime, expected=runtime)
