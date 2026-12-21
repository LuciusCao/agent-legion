"""Terminal ordinary outputs_validation attribution for the Worker event scan (#845)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from shared.redaction import SecretRedactor
from worker.upload.result_metadata import MAX_ERROR_MESSAGE_CHARS

logger = logging.getLogger(__name__)

OUTPUT_VALIDATION_REDACTION_FAILED = "Agent output validation failed (redaction failed)"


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
    """Confirm only a failed validation immediately followed by a normal agent end."""

    def __init__(self) -> None:
        self._pending: _Validation | None = None
        self._confirmed: _Validation | None = None
        self._last_assistant_stop: Any = None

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
                and not event.get("error")
                and not event.get("reason")
            ):
                confirmed = pending
        self._confirmed = confirmed

    def failure(self, exit_code: int, redactor: SecretRedactor) -> str:
        validation = self._confirmed if exit_code == 1 else None
        if validation is None:
            return ""
        sections = []
        if validation.mode != "contract" or not validation.violations:
            if validation.missing:
                sections.append(f"missing outputs: {', '.join(validation.missing)}")
            if validation.violations:
                sections.append(f"violations: {'; '.join(validation.violations)}")
        else:
            sections.append(f"violations: {'; '.join(validation.violations)}")
            if validation.missing:
                sections.append(f"missing outputs: {', '.join(validation.missing)}")
        raw = f"Agent output validation failed (mode={validation.mode}); " + "; ".join(sections)
        try:
            return redactor.redact(raw)[:MAX_ERROR_MESSAGE_CHARS]
        except Exception:
            # #204 broad-except audit: 脱敏失败只降级本归因串为固定占位，绝不外发
            # observer 原文；扫描、归档和 failed 状态保持，异常堆栈由日志保全。
            logger.exception("Output-validation redaction failed; degrading the attribution")
            return OUTPUT_VALIDATION_REDACTION_FAILED
