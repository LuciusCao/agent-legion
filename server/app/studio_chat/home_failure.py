"""Attempt-owned Home ready/failure hooks and pinned old-runtime settlement."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from server.app.services.job_errors import ConflictError
from server.app.studio_chat.startup_cleanup import cleanup_failed_start

if TYPE_CHECKING:
    from server.app.studio_chat.runtime import SessionRuntime
    from server.app.studio_chat.service import StudioChatService


class HomeSwitchIntentFailedError(ConflictError):
    def __init__(self) -> None:
        super().__init__("Home switch intent failed; retry with a new intent")


def home_failure_guard(
    service: StudioChatService,
    session_id: str,
    intent_id: str,
    from_workspace_id: str,
    expected_generation: int,
    startup_attempt_id: str,
) -> Callable[[str], None]:
    def fail(_detail: str) -> None:
        service.db.fail_studio_chat_home_switch(
            session_id,
            intent_id,
            from_workspace_id,
            expected_generation,
            startup_attempt_id,
        )

    return fail


def home_startup_hooks(
    service: StudioChatService,
    session_id: str,
    intent_id: str,
    target_workspace_id: str,
    user_id: str,
    claimed: dict,
    startup_attempt_id: str,
) -> tuple[Callable[[str], None], Callable[[str], None]]:
    failure_guard = home_failure_guard(
        service,
        session_id,
        intent_id,
        str(claimed["from_workspace_id"]),
        int(claimed["session"]["home_generation"]),
        startup_attempt_id,
    )

    def ready(opened_acp_session_id: str) -> None:
        completed = service.db.complete_studio_chat_home_switch(
            session_id,
            intent_id,
            target_workspace_id,
            int(claimed["session"]["home_generation"]),
            int(claimed["generation"]),
            opened_acp_session_id,
            user_id,
            startup_attempt_id,
        )
        if completed is None:
            raise ConflictError("Home switch lost its runtime or generation claim")

    return ready, failure_guard


def settle_home_failure(
    service: StudioChatService,
    session_id: str,
    runtime: SessionRuntime | None,
    error: Exception,
    failure_guard: Callable[[str], None],
) -> None:
    cleanup_failed_start(
        service.db,
        service._runtimes,
        service._runtimes_lock,
        session_id,
        runtime,
        None,
        str(error),
        failure_guard,
    )
    service.store.publish_session(session_id)
