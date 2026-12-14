"""Heartbeat and identifier validation for Studio Agent action requests."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from server.app.services.job_artifact_names import is_plausible_job_id
from server.app.services.job_errors import InvalidOperationError, NotFoundError
from server.app.services.studio_agent_cross_workspace_reads import has_control_characters

logger = logging.getLogger(__name__)


@contextmanager
def _claim_heartbeat(job_db: Any, request_id: str, claim_token: str) -> Iterator[None]:
    stop = threading.Event()

    def renew() -> None:
        while not stop.wait(60):
            try:
                if not job_db.heartbeat_studio_agent_action_request(request_id, claim_token):
                    return
            except Exception:
                # #204 broad-except audit: renewal is best-effort and must not
                # terminate a domain operation; its failure is logged and the
                # fixed claim deadline remains the fail-closed backstop.
                logger.exception("action-request heartbeat failed for %s", request_id)

    thread = threading.Thread(target=renew, name=f"action-request-{request_id}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=65)


def validate_action_identifiers(action: dict[str, Any]) -> None:
    if action["kind"] == "release_package_create":
        for field in ("job_ids", "exclude_ids"):
            if any(not is_plausible_job_id(str(value)) for value in action.get(field, [])):
                raise NotFoundError("Job not found")
        for value in (action.get("filter") or {}).values():
            if isinstance(value, str) and has_control_characters(value):
                raise InvalidOperationError("Job filter contains control characters")
    elif action["kind"] == "run_create":
        for item in action["items"]:
            for field, value in item.items():
                if (
                    field not in {"type", "content"}
                    and isinstance(value, str)
                    and has_control_characters(value)
                ):
                    raise InvalidOperationError(f"Run item {field} contains control characters")
