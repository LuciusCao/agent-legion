"""Studio Agent adapter for the shared RunService submission preparation."""

from __future__ import annotations

from typing import Any

from server.app.services.job_errors import InvalidOperationError
from server.app.services.run_submission import prepare_run_submission


def preflight_run_submission(run_service: Any, target: str, action: dict[str, Any]) -> None:
    preparation = prepare_run_submission(
        run_service,
        target,
        workflow_key=target,
        items=list(action["items"]),
        mode="async" if action.get("mode") == "async" else "sync",
        record_intake=False,
        materialize_text=False,
    )
    if preparation["kind"] == "sync" and preparation["fresh_candidates"] == []:
        raise InvalidOperationError("No tasks were resolved from input")
