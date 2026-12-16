"""Persistent startup-attempt guards shared by create, resume and Home."""

from collections.abc import Callable

from server.app.jobs import JobQueries


def startup_registration_fenced(db: JobQueries, session_id: str, startup_attempt_id: str) -> bool:
    row = db.get_studio_chat_startup_state(session_id)
    return (
        row is None
        or row["deleted_at"] is not None
        or row["archived_at"] is not None
        or row["status"] != "starting"
        or row["startup_attempt_id"] != startup_attempt_id
    )


def startup_ready_error(db: JobQueries, session_id: str, startup_attempt_id: str) -> str | None:
    row = db.get_studio_chat_startup_state(session_id)
    if row is None or row["startup_attempt_id"] != startup_attempt_id:
        return "agent startup failed"
    if row["status"] != "idle":
        return str(row.get("error_detail") or "agent startup failed")
    return None


def generic_startup_failure_guard(
    db: JobQueries, session_id: str, startup_attempt_id: str
) -> Callable[[str], None]:
    def fail(detail: str) -> None:
        db.fail_studio_chat_startup(session_id, startup_attempt_id, detail)

    return fail
