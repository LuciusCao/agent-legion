"""Spawn a claimed resume with persistent attempt ownership and recovery baselines."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.app.studio_chat.background_baseline import CompletionBaseline
from server.app.studio_chat.callbacks import ServiceCallbacks
from server.app.studio_chat.spawn import spawn_session_runtime as spawn_claimed_runtime
from server.app.studio_chat.startup_guards import generic_startup_failure_guard
from server.app.studio_chat.wire_baseline import WireBaseline

if TYPE_CHECKING:
    from server.app.studio_chat.service import StudioChatService


def spawn_session_runtime(
    service: StudioChatService,
    session_id: str,
    user_id: str,
    claimed: dict[str, Any],
    agent: dict[str, Any],
    attempt_id: str,
    background_baseline: CompletionBaseline | None,
    wire_baseline: WireBaseline | None,
) -> None:
    spawn_claimed_runtime(
        service.db,
        service._settings,
        service._registry,
        service._runtimes,
        service._runtimes_lock,
        ServiceCallbacks(service, session_id),
        session_id,
        agent,
        user_id,
        str(claimed["home_workspace_id"]),
        startup_attempt_id=attempt_id,
        failure_guard=generic_startup_failure_guard(service.db, session_id, attempt_id),
        resume_acp_session_id=claimed["acp_session_id"],
        resume_history=True,
        home_generation=int(claimed["home_generation"]),
        background_baseline=background_baseline,
        wire_baseline=wire_baseline,
        store=service.store,
    )
