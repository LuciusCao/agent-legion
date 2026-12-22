"""Terminal event attribution within the Worker event scan (#845)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from shared.output_truncation import OutputTruncation
from shared.pi_model_error import fold_model_error, model_error_for_exit
from shared.redaction import SecretRedactor
from worker.upload.output_validation_error import OutputValidationError


class TerminalModelError:
    """Delegate truncation/validation observation and select terminal attribution.

    Raw event text stays private to the observers. Model errors use the scan's
    separately redacted string; validation errors are redacted before their cut.
    Agent-end comparison uses the assistant candidate captured before that event.
    Restored scans cannot re-confirm exit-1 model errors from lossy compressed events.
    """

    def __init__(self, execution_dir: Path, *, restored: bool = False) -> None:
        self.truncation = OutputTruncation()
        self.output_validation = OutputValidationError(execution_dir, restored=restored)
        self._model_error: str | None = None
        self._assistant_error: str | None = None
        self._restored = restored
        self.agent_end_confirmed = False

    def observe(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        candidate = self._assistant_error
        model_error = self._model_error
        self.agent_end_confirmed = (
            kind == "agent_end"
            and self.truncation.last_stop == "error"
            and candidate is not None
            and candidate == model_error
            and not event.get("reason")
            and event.get("error") == candidate
        )
        self.truncation.observe(event)
        self._model_error = fold_model_error(event, self._model_error)
        if kind == "message_end":
            message = event.get("message")
            if isinstance(message, dict) and message.get("role") == "assistant":
                error = message.get("errorMessage")
                self._assistant_error = str(error) if error else None
        self.output_validation.observe(event)

    def failure(
        self,
        expected: Sequence[str],
        produced: Sequence[str],
        exit_code: int,
        model_error: str | None,
        redactor: SecretRedactor,
    ) -> str | None:
        confirmed = self.agent_end_confirmed and not self._restored
        return (
            self.truncation.failure(expected, produced, exit_code)
            or model_error_for_exit(exit_code, model_error, agent_end_confirmed=confirmed)
            or self.output_validation.failure(exit_code, redactor)
        )
