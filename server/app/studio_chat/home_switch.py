"""Confirmed Home migration with durable intent and runtime-generation fencing."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import uuid4

from server.app.auth.studio_agent_workspace_access import current_workspace_role
from server.app.services.input_validation import has_control_characters
from server.app.services.job_errors import ConflictError, ForbiddenError, NotFoundError
from server.app.studio_chat import home_failure
from server.app.studio_chat.background_baseline import capture_resume_baseline
from server.app.studio_chat.callbacks import ServiceCallbacks
from server.app.studio_chat.lifecycle import starting_operation
from server.app.studio_chat.session_orphan import reject_orphaned_session
from server.app.studio_chat.spawn import spawn_session_runtime
from server.app.studio_chat.unprompted_queue import holding, refresh
from server.app.studio_chat.wire_baseline import capture_wire_baseline

if TYPE_CHECKING:
    from server.app.studio_chat.service import StudioChatService


def _validate_intent(intent: dict[str, Any], target: str, expected_generation: int) -> None:
    if (
        intent["target_workspace_id"] != target
        or int(intent["expected_generation"]) != expected_generation
    ):
        raise ConflictError("Home switch intent was already used with different parameters")


def _require_target_editor(
    service: StudioChatService, target_workspace_id: str, user: dict[str, Any]
) -> None:
    if has_control_characters(target_workspace_id):
        raise NotFoundError("Workspace not found")
    if service.db.get_workspace(target_workspace_id) is None:
        raise NotFoundError("Workspace not found")
    role = current_workspace_role(service.db, target_workspace_id, user)
    if role is None:
        raise NotFoundError("Workspace not found")
    if role not in {"editor", "admin"}:
        raise ForbiddenError("Insufficient workspace role")


def switch_home(
    service: StudioChatService,
    session_id: str,
    workspace_id: str,
    user: dict[str, Any],
    target_workspace_id: str,
    expected_generation: int,
    intent_id: str,
) -> dict[str, Any]:
    session = service.get_session(session_id, workspace_id)
    existing = service.db.get_studio_chat_home_switch(session_id, intent_id)
    if existing is not None:
        _validate_intent(existing, target_workspace_id, expected_generation)
        if existing["status"] == "failed":
            raise home_failure.HomeSwitchIntentFailedError()
        return session
    _require_target_editor(service, target_workspace_id, user)
    if session["status"] in {"closed", "error"}:
        raise ConflictError("Resume the chat session before switching Home")
    runtime = service.runtime(session_id)
    if runtime is None:
        reject_orphaned_session(service, session_id, session)

    attempt_id = uuid4().hex
    claim_acquired = False
    runtime_cleanup_required = False
    refresh(runtime)
    try:
        with runtime.lock:
            if (
                runtime.turn_open
                or runtime.inbound_pending
                or runtime.compacting
                or holding(runtime)
            ):
                raise ConflictError("Chat session has active or queued runtime work")
            if runtime.closed or service.runtime(session_id) is not runtime:
                raise ConflictError("Chat session runtime changed; retry the Home switch")
            claimed = service.db.claim_studio_chat_home_switch(
                session_id,
                workspace_id,
                intent_id,
                target_workspace_id,
                expected_generation,
                startup_attempt_id=attempt_id,
            )
            outcome = claimed["outcome"]
            if outcome == "not_found":
                raise NotFoundError("Chat session not found")
            if outcome == "intent_conflict":
                raise ConflictError("Home switch intent was already used with different parameters")
            if outcome == "intent_failed":
                raise home_failure.HomeSwitchIntentFailedError()
            if outcome == "generation_conflict":
                raise ConflictError("Home workspace changed; reload before switching")
            if outcome == "busy":
                raise ConflictError(f"Chat session is busy ({claimed['status']})")
            if outcome in {"replay", "noop"}:
                return dict(claimed["session"])
            if outcome != "claimed":
                raise ConflictError("Home switch was not accepted")
            commit_ready, fail_claim = home_failure.home_startup_hooks(
                service,
                session_id,
                intent_id,
                target_workspace_id,
                str(user["id"]),
                claimed,
                attempt_id,
            )
            claim_acquired = True
            runtime_cleanup_required = True
            # Removing this generation before releasing its lock fences late ACP
            # callbacks; teardown still owns the blocking close outside the lock.
            with service._runtimes_lock:
                if service._runtimes.get(session_id) is not runtime:
                    raise ConflictError("Chat session runtime changed; retry the Home switch")
                service._runtimes.pop(session_id)
                runtime.closed = True
                runtime.background_stop.set()
            service.store.publish_session(session_id)

        generation = int(claimed["generation"])
        background_baseline = capture_resume_baseline(
            str(service._settings.root_dir), session["acp_session_id"]
        )
        service.teardown_runtime(session_id, runtime, expected=runtime)
        runtime_cleanup_required = False
        agent = service._registry.find_agent(str(session["agent_id"]))
        if agent is None:
            raise ConflictError(f"Unknown studio agent: {session['agent_id']}")
        wire_baseline = capture_wire_baseline(
            str(service._settings.root_dir),
            session["acp_session_id"],
            command=str(agent["command"]),
            args=[str(arg) for arg in agent.get("args", [])],
            env=None,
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
            str(user["id"]),
            target_workspace_id,
            startup_attempt_id=attempt_id,
            resume_acp_session_id=session["acp_session_id"],
            resume_history=True,
            background_baseline=background_baseline,
            wire_baseline=wire_baseline,
            home_generation=generation,
            ready_hook=commit_ready,
            failure_guard=fail_claim,
            store=service.store,
        )
    except Exception as exc:
        # #204 broad-except audit: only this attempt's acquired claim may become
        # a resumable error/failed intent; the original exception propagates.
        if claim_acquired:
            home_failure.settle_home_failure(
                service,
                session_id,
                runtime if runtime_cleanup_required else None,
                exc,
                fail_claim,
            )
        raise
    service.store.append_message_if_live(
        session_id,
        "status",
        "system",
        {
            "event": "home_switched",
            "from_workspace_id": claimed["from_workspace_id"],
            "to_workspace_id": target_workspace_id,
            "home_generation": generation,
        },
        ("idle",),
    )
    service.store.publish_session(session_id)
    return service.get_session(session_id, workspace_id)


class StudioChatHomeServiceMixin:
    switch_home = starting_operation(switch_home)
