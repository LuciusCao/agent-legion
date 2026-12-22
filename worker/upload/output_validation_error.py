"""Terminal ordinary outputs_validation attribution for the Worker event scan (#845)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shared.redaction import SecretRedactor
from worker.upload.output_validation_attestation import attested_output_validation_mode
from worker.upload.output_validation_message import output_validation_message


@dataclass(frozen=True)
class _Validation:
    mode: str
    missing: tuple[str, ...]
    violations: tuple[str, ...]


def _strings(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))


class OutputValidationError:
    """Confirm a final failed validation and preserve the raw-scan verdict for restore."""

    def __init__(self, execution_dir: Path, *, restored: bool) -> None:
        self._pending: _Validation | None = None
        self._confirmed: _Validation | None = None
        self._last_assistant_stop: Any = None
        self._attestation = execution_dir / ".output-validation-attestation.json"
        self._restored = restored

    def observe(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "message_end":
            message = event.get("message")
            if isinstance(message, dict) and message.get("role") == "assistant":
                self._last_assistant_stop = message.get("stopReason")
        confirmed = None
        if kind == "outputs_validation":
            self._pending = _Validation(
                str(event.get("mode") or "unknown"),
                _strings(event.get("missing")),
                _strings(event.get("violations")),
            )
        else:
            pending, self._pending = self._pending, None
            if (
                kind == "agent_end"
                and pending is not None
                and (pending.missing or pending.violations)
                and self._last_assistant_stop != "error"
                and not (event.get("error") or event.get("reason"))
            ):
                confirmed = pending
        self._confirmed = confirmed

    def failure(self, exit_code: int, redactor: SecretRedactor) -> str:
        if exit_code != 1:
            return ""
        validation = self._confirmed
        mode = attested_output_validation_mode(
            self._attestation,
            restored=self._restored,
            confirmed=validation is not None,
            mode=validation.mode if validation else None,
        )
        if validation is None or mode is None:
            return ""
        return output_validation_message(mode, validation.missing, validation.violations, redactor)
