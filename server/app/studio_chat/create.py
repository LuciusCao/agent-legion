"""Studio chat creation with a persistent startup-attempt identity."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import uuid4

from server.app.services.job_errors import ConflictError, InvalidOperationError
from server.app.studio_chat.callbacks import ServiceCallbacks
from server.app.studio_chat.spawn import spawn_session_runtime
from server.app.studio_chat.startup_guards import generic_startup_failure_guard

if TYPE_CHECKING:
    from server.app.studio_chat.service import StudioChatService


def create_chat_session(
    service: StudioChatService, workspace_id: str, user_id: str, agent_id: str
) -> dict[str, Any]:
    from server.app.studio_chat import service as service_module

    max_active = service_module.MAX_ACTIVE_STUDIO_CHAT_SESSIONS
    agent = service._registry.find_agent(agent_id)
    if agent is None:
        raise InvalidOperationError(f"Unknown studio agent: {agent_id}")
    command = str(agent["command"])
    if not service._probe.available(command):
        raise InvalidOperationError(
            f"Studio agent '{agent_id}' is not available on this host"
            f" (command not found: {command})"
        )
    # The cap check rides the same transaction as the INSERT under an advisory
    # lock, so concurrent creators cannot each pass a separate count check.
    attempt_id = uuid4().hex
    session_id = service.db.create_studio_chat_session(
        workspace_id,
        user_id,
        agent_id,
        max_active=max_active,
        startup_attempt_id=attempt_id,
    )
    if session_id is None:
        raise ConflictError(
            f"Too many active studio chat sessions (limit {max_active});"
            " close an existing session first"
        )
    spawn_session_runtime(
        service.db,
        service._settings,
        service._registry,
        service._runtimes,
        service._runtimes_lock,
        ServiceCallbacks(service, session_id),
        session_id,
        agent,
        user_id,
        workspace_id,
        startup_attempt_id=attempt_id,
        failure_guard=generic_startup_failure_guard(service.db, session_id, attempt_id),
        store=service.store,
    )
    service.store.publish_session(session_id)
    return service.get_session(session_id)
