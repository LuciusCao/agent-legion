"""Closed/error session resume path (split from service.py for file budget).

The service keeps a thin ``resume_session`` delegate; everything after the
startup admission lives here so the claim/teardown/spawn ordering stays in one
auditable place, mirroring how spawn.py owns the shared start path. Access to
the service's private collaborators matches the package idiom (callbacks.py
forwards into ``service._on_*``; tests monkeypatch ``service._registry``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.app.services.job_errors import ConflictError
from server.app.studio_chat.background_baseline import capture_resume_baseline
from server.app.studio_chat.callbacks import ServiceCallbacks
from server.app.studio_chat.empty_turn_retry import retry_empty_turn
from server.app.studio_chat.resume_preflight import require_resumable_agent
from server.app.studio_chat.spawn import spawn_session_runtime
from server.app.studio_chat.wire_baseline import capture_wire_baseline

if TYPE_CHECKING:
    from server.app.studio_chat.service import StudioChatService

_ARCHIVED_DETAIL = "Chat session is archived; unarchive it before continuing"


def resume_session(
    service: StudioChatService,
    session_id: str,
    workspace_id: str,
    user_id: str,
    *,
    from_statuses: tuple[str, ...] = ("closed", "error"),
    agent: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Rebuild the runtime of a from-statuses session; history is kept.

    The agent regains context two ways (session_load.open_acp_session):
    ACP session/load of the prior acp_session_id when the
    freshly-initialized agent advertises loadSession, otherwise a fresh
    ACP session plus the persisted transcript injected once into the
    first post-resume prompt (runtime.resume_transcript_pending).
    Resuming a session that is still live on this server is an idempotent
    no-op — except an idle session whose last turn was confirmed empty,
    where it replays that message once (#882, empty_turn_retry).

    from_statuses (#1238): the manual entry keeps ("closed", "error"); the
    send-path auto-resume passes ("idle", "error") — the claim then moves
    idle -> starting in one capacity-checked statement (no intermediate
    uncounted error state, codex round-4 P1) and never reopens a closed row.
    agent (#1238 codex round-4 P2-1): the caller's preflighted agent rides the
    chain instead of being re-resolved after the first write.
    """
    from server.app.studio_chat import service as service_module

    session = service.get_session(session_id, workspace_id)
    if session.get("archived_at") is not None:
        # #924: an archived session continues only after unarchive (the
        # claim SQL and the spawn fence refuse the stamp too).
        raise ConflictError(_ARCHIVED_DETAIL)
    if session["status"] not in from_statuses:
        runtime = service.runtime(session_id)
        if runtime is not None:
            # #882: on a live idle session 「继续对话」 replays a confirmed
            # empty turn's message (at most once); otherwise a no-op.
            if session["status"] == "idle" and retry_empty_turn(service, session_id, runtime):
                return service.get_session(session_id)
            return session
        # Live status without a runtime must not be respawned blind: the
        # startup reaper owns that reconciliation (marks it error, after
        # which it becomes resumable).
        raise ConflictError(f"Chat session is {session['status']} and cannot be resumed")
    # A resumable session can still have a registered runtime winding
    # down (fatal error -> _on_exit window) or left over by a reap that
    # raced a live handle: the resume winner settles it below, right
    # after the atomic claim.
    if agent is None:
        agent = require_resumable_agent(service, session)
    # Atomic from-statuses -> starting claim under the creation cap's
    # advisory lock: a resume spawns a subprocess, so it counts against
    # the same active-session cap and cannot race creators past it. The
    # cap constant is read through the service module at call time so
    # tests monkeypatching it keep working.
    max_active = service_module.MAX_ACTIVE_STUDIO_CHAT_SESSIONS
    baseline = capture_resume_baseline(str(service._settings.root_dir), session["acp_session_id"])
    if not service.db.claim_studio_chat_resume(
        session_id, max_active=max_active, from_statuses=from_statuses
    ):
        current = service.db.get_studio_chat_session(session_id) or {}
        if current.get("archived_at") is not None:
            raise ConflictError(_ARCHIVED_DETAIL)
        if current.get("status") not in from_statuses:
            raise ConflictError("Chat session was resumed concurrently")
        raise ConflictError(
            f"Too many active studio chat sessions (limit {max_active});"
            " close an existing session first"
        )
    # Winner-only teardown, strictly after the atomic claim and before
    # the spawn: teardown pops the registry's CURRENT entry (never the
    # caller's snapshot), so a pre-claim teardown let a resume that went
    # on to lose the claim destroy the winner's freshly registered
    # runtime. Idempotent no-op when the registry holds nothing.
    service.teardown_runtime(session_id, service.runtime(session_id))
    # Re-read after the claim (cross-process discipline): the row we
    # spawn for is the one we just transitioned, never a stale snapshot.
    claimed = service.get_session(session_id, workspace_id)
    # #938: the wire-journal baseline is taken while nobody can write it —
    # the old agent process is reaped (teardown above), the new one is not
    # spawned yet. Whatever the new process writes during session/load, before
    # on_ready or before the watcher's first poll lands after it.
    wire_baseline = capture_wire_baseline(
        str(service._settings.root_dir),
        claimed["acp_session_id"],
        command=str(agent["command"]),
        args=[str(arg) for arg in agent.get("args", [])],
        env=None,
    )
    handle = spawn_session_runtime(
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
        resume_acp_session_id=claimed["acp_session_id"],
        home_generation=int(claimed["home_generation"]),
        background_baseline=baseline,
        wire_baseline=wire_baseline,
        store=service.store,
    )
    runtime = service.runtime(session_id)
    if runtime is not None and not handle.loaded_existing:
        with runtime.lock:
            runtime.resume_transcript_pending = True
    # A close that raced the spawn owns the final state: the misleading
    # session_resumed row must not land on an already-closed timeline.
    latest = service.db.get_studio_chat_session(session_id) or {}
    if str(latest.get("status")) in ("starting", "idle", "running", "awaiting_permission"):
        service.store.append_message(session_id, "status", "system", {"event": "session_resumed"})
    service.store.publish_session(session_id)
    return service.get_session(session_id)
