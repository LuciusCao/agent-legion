"""Studio chat session service (phase 3 chunk 4): lifecycle + run state machine.

One chat session = one ACP agent subprocess (AcpSessionHandle) plus its
persisted timeline. The service owns the registry of live handles, delegates
the permission policy to studio_chat.permissions (MCP tool calls auto-approve —
the scoped token is already the authority boundary; local read-only kinds
auto-approve; everything else goes to the human, with a per-session allow-all
switch), tracks the behavioural MCP-visibility smoke signal (a session where
no turn ever showed an agent-legion tool call gets a one-time advisory hint
after its first completed turn — cancelled turns and no-tool Q&A turns are
not treated as wiring failures), and forwards everything to SSE subscribers
through the shared event bus.

All callback entry points (on_ready/on_update/...) run on the session's ACP
thread (delegated to ``AcpEventHandlers``); public entry points run on
FastAPI worker threads. Durable writes + publishes go through
``StudioChatStore``. Mutable runtime state is guarded by a per-session lock;
DB rows are the durable source of truth for status.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from server.app.events.bus import EventBus
from server.app.jobs import JobQueries
from server.app.services.job_errors import ConflictError, InvalidOperationError, NotFoundError
from server.app.settings import Settings
from server.app.studio_chat.admission import send_message
from server.app.studio_chat.availability import AgentAvailabilityProbe
from server.app.studio_chat.background_wakeup import cancel_wakeup
from server.app.studio_chat.callbacks import ServiceCallbacks
from server.app.studio_chat.lifecycle import ServiceLifecycle, starting_operation
from server.app.studio_chat.message_pages import get_message, list_messages_page
from server.app.studio_chat.permissions import settle_pending_permissions
from server.app.studio_chat.registry import StudioAgentRegistryStore
from server.app.studio_chat.resume import resume_session
from server.app.studio_chat.retention import studio_chat_retention_days
from server.app.studio_chat.runtime import SessionRuntime
from server.app.studio_chat.session_archive import archive_session, unarchive_session
from server.app.studio_chat.session_close import close_session
from server.app.studio_chat.session_delete import delete_session
from server.app.studio_chat.spawn import spawn_session_runtime
from server.app.studio_chat.store import StudioChatStore
from server.app.studio_chat.teardown import teardown_runtime
from server.app.studio_chat.turn_watchdog import cancel_handle

if TYPE_CHECKING:
    from server.app.studio_chat.events import AcpEventHandlers
    from server.app.studio_chat.session_config_state import OpenedAcpSession

logger = logging.getLogger(__name__)

# Global cap on live chat sessions (#158): every session owns an agent
# subprocess, a dedicated thread/event loop, and a minted scoped token, so
# unbounded creation is a resource-DoS surface. Closed/errored sessions do
# not count; the check re-reads the DB at create time.
MAX_ACTIVE_STUDIO_CHAT_SESSIONS = 32


class StudioChatService:
    def __init__(
        self,
        job_db: JobQueries,
        settings: Settings,
        bus: EventBus | None,
        probe: AgentAvailabilityProbe | None = None,
    ) -> None:
        self._db = job_db
        self._settings = settings
        self._bus = bus
        self._registry = StudioAgentRegistryStore(job_db)
        self._probe = probe if probe is not None else AgentAvailabilityProbe()
        self._runtimes: dict[str, SessionRuntime] = {}
        self._runtimes_lock = threading.Lock()
        # #1121 send-path auto-resume serializer (send_resume.py), keyed by
        # session id; guarded by _runtimes_lock.
        self._send_resume_locks: dict[str, threading.Lock] = {}
        self._lifecycle = ServiceLifecycle()
        self.store = StudioChatStore(job_db, bus)

    # ServiceBackend protocol surface (events.py / permissions.py consumers).

    @property
    def db(self) -> JobQueries:
        return self._db

    @property
    def settings(self) -> Settings:
        return self._settings

    def runtime(self, session_id: str) -> SessionRuntime | None:
        with self._runtimes_lock:
            return self._runtimes.get(session_id)

    def teardown_runtime(
        self,
        session_id: str,
        runtime: SessionRuntime | None,
        *,
        close_handle: bool = True,
        expected: SessionRuntime | None = None,
    ) -> bool:
        args = (self._db, self._runtimes, self._runtimes_lock, session_id, runtime)
        return teardown_runtime(*args, close_handle=close_handle, expected=expected)

    # -- registry (agent catalog) ----------------------------------------

    def warm_availability_probe(self) -> None:
        """Startup probe of every registered agent command (log-only)."""
        agents = self._registry.get()["agents"]
        results = self._probe.probe_all([str(agent["command"]) for agent in agents])
        for agent in agents:
            if not results.get(str(agent["command"])):
                logger.warning(
                    "studio agent %s command not found on this host: %s",
                    agent.get("id"),
                    agent["command"],
                )

    def list_available_agents(self) -> list[dict[str, Any]]:
        """Picker view for non-admin users: id/label of agents whose command
        resolves on this host — never the command line, never missing agents."""
        document = self._registry.get()
        return [
            {"id": str(agent["id"]), "label": str(agent.get("label") or agent["id"])}
            for agent in document["agents"]
            if self._probe.available(str(agent["command"]))
        ]

    # -- session lifecycle ------------------------------------------------

    @starting_operation
    def create_session(self, workspace_id: str, user_id: str, agent_id: str) -> dict[str, Any]:
        agent = self._registry.find_agent(agent_id)
        if agent is None:
            raise InvalidOperationError(f"Unknown studio agent: {agent_id}")
        command = str(agent["command"])
        if not self._probe.available(command):
            raise InvalidOperationError(
                f"Studio agent '{agent_id}' is not available on this host"
                f" (command not found: {command})"
            )
        # The cap check rides the same transaction as the INSERT under an
        # advisory lock (#158 review): a separate count-then-insert would let
        # concurrent creators all pass and each spawn a subprocess.
        session_id = self._db.create_studio_chat_session(
            workspace_id, user_id, agent_id, max_active=MAX_ACTIVE_STUDIO_CHAT_SESSIONS
        )
        if session_id is None:
            raise ConflictError(
                f"Too many active studio chat sessions (limit {MAX_ACTIVE_STUDIO_CHAT_SESSIONS});"
                " close an existing session first"
            )
        spawn_session_runtime(
            self._db,
            self._settings,
            self._registry,
            self._runtimes,
            self._runtimes_lock,
            ServiceCallbacks(self, session_id),
            session_id,
            agent,
            user_id,
            workspace_id,
            store=self.store,
        )
        self.store.publish_session(session_id)
        return self.get_session(session_id)

    def list_sessions(
        self, workspace_id: str, *, archived: bool = False, user_id: str | None = None
    ) -> list[dict[str, Any]]:
        rows = self._db.list_studio_chat_sessions(workspace_id, archived=archived)
        if user_id is None:
            return rows
        return [row for row in rows if str(row["user_id"]) == user_id]

    def retention_days(self) -> int:
        """Instance chat retention window (#1041; 0 = disabled), read fresh."""
        return studio_chat_retention_days(self._db)

    def get_session(
        self, session_id: str, workspace_id: str | None = None, *, include_deleted: bool = False
    ) -> dict[str, Any]:
        """Public session read; a soft-deleted row (#872) is 404 like a
        missing one — only the delete path itself reads past the stamp."""
        session = self._db.get_studio_chat_session(session_id)
        if (
            session is None
            or (workspace_id is not None and session["workspace_id"] != workspace_id)
            or (session.get("deleted_at") is not None and not include_deleted)
        ):
            raise NotFoundError("Chat session not found")
        return session

    def rename_session(self, session_id: str, workspace_id: str, title: str) -> dict[str, Any]:
        self.get_session(session_id, workspace_id)
        self._db.update_studio_chat_session(session_id, title=title)
        session = self.get_session(session_id)
        self.store.publish_session(session_id)
        return session

    def close_session(self, session_id: str, workspace_id: str) -> dict[str, Any]:
        return close_session(self, session_id, workspace_id)

    def delete_session(self, session_id: str, workspace_id: str) -> None:
        """Soft delete (#872): stamp first, then close the runtime (see
        studio_chat.session_delete for the ordering argument)."""
        delete_session(self, session_id, workspace_id)

    def archive_session(self, session_id: str, workspace_id: str) -> dict[str, Any]:
        """Recoverable archive (#924): stamp, then close like delete does
        (see studio_chat.session_archive); unarchive never spawns."""
        return archive_session(self, session_id, workspace_id)

    def unarchive_session(self, session_id: str, workspace_id: str) -> dict[str, Any]:
        return unarchive_session(self, session_id, workspace_id)

    @starting_operation
    def resume_session(self, session_id: str, workspace_id: str, user_id: str) -> dict[str, Any]:
        """Rebuild the runtime of a closed/error session; history is kept.

        Thin delegate — the claim/teardown/spawn state machine lives in
        studio_chat.resume (file budget).
        """
        return resume_session(self, session_id, workspace_id, user_id)

    # -- messaging ---------------------------------------------------------

    def send_message(
        self, session_id: str, workspace_id: str, text: str, user_id: str | None = None
    ) -> dict[str, Any]:
        return send_message(self, session_id, workspace_id, text, user_id=user_id)

    def list_messages(
        self, session_id: str, workspace_id: str, *, after_seq: int = 0
    ) -> list[dict[str, Any]]:
        self.get_session(session_id, workspace_id)
        return self._db.list_studio_chat_messages(session_id, after_seq=after_seq)

    def list_messages_page(self, session_id: str, workspace_id: str, **cursors: Any):
        """Paged read for the messages endpoint (#1120 PR-3); thin delegate —
        the typed cursor contract lives in studio_chat.message_pages."""
        return list_messages_page(self, session_id, workspace_id, **cursors)

    def get_message(self, session_id: str, workspace_id: str, message_id: str) -> dict[str, Any]:
        """Single-message point read (#1236); thin delegate — see studio_chat.message_pages."""
        return get_message(self, session_id, workspace_id, message_id)

    def cancel(self, session_id: str, workspace_id: str) -> dict[str, Any]:
        requested_at, session = time.monotonic(), self.get_session(session_id, workspace_id)
        runtime = self.runtime(session_id)
        if runtime is not None and self.runtime(session_id) is runtime and not runtime.closed:
            # Arm and send before any blocking runtime.lock acquisition: an ACP
            # callback holding that lock cannot postpone the independent grace.
            cancel_handle(runtime, requested_at)
            with runtime.lock:
                if self.runtime(session_id) is runtime and not runtime.closed:
                    cancel_wakeup(runtime)
                    settle_pending_permissions(runtime)
        if session["status"] in ("running", "awaiting_permission"):
            self.store.append_message(session_id, "status", "system", {"event": "cancel_requested"})
        return self.get_session(session_id)

    def set_allow_all_permissions(
        self, session_id: str, workspace_id: str, enabled: bool
    ) -> dict[str, Any]:
        session = self.get_session(session_id, workspace_id)
        if session["status"] == "closed":
            raise ConflictError("Chat session is closed")
        self._db.update_studio_chat_session(session_id, allow_all_permissions=enabled)
        self.store.publish_session(session_id)
        return self.get_session(session_id)

    # Agent-side session mode / config option switching (#368) has no facade
    # method: routes call studio_chat.session_config directly with this
    # service (file budget; same layering as the resume delegate).

    def set_selected_node(
        self, session_id: str, workspace_id: str, node_key: str | None
    ) -> dict[str, Any]:
        """Record the human's live Studio node selection on the session row;
        the session's agent reads it back via the get_studio_context tool."""
        self.get_session(session_id, workspace_id)
        # No SSE publish: the selection only feeds get_studio_context (live DB
        # read); the pushing client already knows the value.
        self._db.update_studio_chat_session(session_id, selected_node_key=node_key)
        return self.get_session(session_id)

    def set_draft_yaml(self, session_id: str, workspace_id: str, draft_yaml: str) -> dict[str, Any]:
        self.get_session(session_id, workspace_id)
        # No SSE publish (same reasoning as set_selected_node): the draft only
        # feeds get_studio_context; the pushing client already knows the value.
        self._db.update_studio_chat_session(session_id, draft_yaml=draft_yaml)
        return self.get_session(session_id)

    def respond_permission(
        self,
        session_id: str,
        workspace_id: str,
        request_id: str,
        *,
        option_id: str | None,
        deny: bool,
    ) -> None:
        self.get_session(session_id, workspace_id)
        runtime = self.runtime(session_id)
        if runtime is None:
            raise NotFoundError("Permission request not found or already resolved")
        with runtime.lock:
            # The event is the settled criterion (#158): an answer keeps the
            # request id until its resolved row is durable, while a duplicate
            # answer still 404s instead of writing an orphan decision.
            pending = runtime.pending_permissions.get(request_id)
            if pending is None or pending.event.is_set():
                raise NotFoundError("Permission request not found or already resolved")
            pending.decision = {"deny": True} if deny else {"option_id": option_id}
            pending.event.set()

    # -- callbacks from the ACP session thread (events.py) -----------------

    def _on_ready(
        self, session_id: str, capabilities: dict[str, Any], opened: OpenedAcpSession
    ) -> None:
        self._events().on_ready(session_id, capabilities, opened)

    def _on_update(self, session_id: str, update: dict[str, Any]) -> None:
        self._events().on_update(session_id, update)

    def _on_permission_request(
        self, session_id: str, tool_call: dict[str, Any], options: list[dict[str, Any]]
    ) -> dict[str, Any]:
        return self._events().on_permission_request(session_id, tool_call, options)

    def _on_turn_end(self, session_id: str, stop_reason: str, *, timed_out: bool = False) -> None:
        self._events().on_turn_end(session_id, stop_reason, timed_out=timed_out)

    def _on_turn_timeout(self, session_id: str) -> None:
        """#664: the prompt-turn ladder is about to auto-cancel a timed-out
        turn. Settle parked permissions as denied first — an agent parked on
        a permission response can only end its prompt after the reply
        arrives, so skipping this would misread the healthy session as
        wedged once the post-cancel grace expires."""
        runtime = self.runtime(session_id)
        if runtime is not None:
            settle_pending_permissions(runtime)

    def _on_error(self, session_id: str, detail: str, *, fatal: bool) -> None:
        self._events().on_error(session_id, detail, fatal=fatal)

    def _on_exit(self, session_id: str, *, close_initiated: bool = False) -> None:
        self._events().on_exit(session_id, close_initiated=close_initiated, expected=None)

    def _events(self) -> AcpEventHandlers:
        from server.app.studio_chat.events import AcpEventHandlers

        return AcpEventHandlers(self)

    # -- shutdown ------------------------------------------------------------

    def reap_zombie_sessions(self) -> None:
        """Rebuild persistent terminals before making interrupted rows resumable."""
        from server.app.studio_chat.restart_settlement import reconcile_zombie_sessions

        reconcile_zombie_sessions(self)

    def shutdown(self) -> None:
        """Close every live session (backend shutdown hook)."""
        with self._lifecycle.shutdown():
            with self._runtimes_lock:
                items = list(self._runtimes.items())
            for session_id, runtime in items:
                try:
                    with runtime.lock:
                        if self.runtime(session_id) is runtime:
                            self._db.update_studio_chat_session(
                                session_id, status="closed", closed_at=datetime.now(UTC)
                            )
                except Exception:
                    # #204 broad-except audit: shutdown safety net. A failed
                    # status write must not skip subprocess/token cleanup;
                    # startup reconciliation repairs the row, traceback stays.
                    logger.warning(
                        "failed to mark studio chat session %s closed", session_id, exc_info=True
                    )
                self.teardown_runtime(session_id, runtime, expected=runtime)
