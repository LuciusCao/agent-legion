"""Read-only acceptance projection for unresolved Studio Agent publish requests."""

from __future__ import annotations

from typing import Any

from server.app.services.job_errors import ConflictError


def accepted(service: Any, row: dict) -> dict | None:
    action = service._action(row)
    if row["status"] != "confirming" or action["kind"] != "node_code_publish":
        return None
    try:
        result, accepted = service._recovered_result(row, action)
    except ConflictError:
        return None
    return result if accepted else None
