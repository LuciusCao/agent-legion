"""Terminal model-error confirmation within the Worker event scan (#845)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from shared.output_truncation import OutputTruncation
from shared.pi_model_error import fold_model_error, model_error_for_exit


class TerminalModelError:
    """Delegate truncation observation and confirm a terminal model error.

    Raw event text stays private to the equality check. The scan's separately
    redacted model_error remains the only string eligible for result metadata.
    """

    def __init__(self) -> None:
        self.truncation = OutputTruncation()
        self._model_error: str | None = None
        self.agent_end_confirmed = False

    def observe(self, event: dict[str, Any]) -> None:
        self.truncation.observe(event)
        self._model_error = fold_model_error(event, self._model_error)
        self.agent_end_confirmed = (
            event.get("type") == "agent_end"
            and self.truncation.last_stop == "error"
            and self._model_error is not None
            and not event.get("reason")
            and event.get("error") == self._model_error
        )

    def failure(
        self,
        expected: Sequence[str],
        produced: Sequence[str],
        exit_code: int,
        model_error: str | None,
    ) -> str | None:
        return self.truncation.failure(expected, produced, exit_code) or model_error_for_exit(
            exit_code, model_error, agent_end_confirmed=self.agent_end_confirmed
        )
