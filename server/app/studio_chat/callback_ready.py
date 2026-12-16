"""One-shot readiness commit before any background watcher starts."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from server.app.studio_chat.callbacks import ServiceCallbacks


def start_ready_runtime(callbacks: ServiceCallbacks, acp_session_id: str) -> None:
    runtime = callbacks.runtime
    if runtime is None:
        return
    hook = callbacks.ready_hook
    callbacks.ready_hook = None
    if hook is not None:
        hook(acp_session_id)
    from server.app.studio_chat.background_wakeup import start_watcher
    from server.app.studio_chat.unprompted_turns import start_unprompted_watcher

    start_watcher(callbacks._service, callbacks._session_id, runtime, acp_session_id)
    start_unprompted_watcher(callbacks._service, callbacks._session_id, runtime, acp_session_id)
