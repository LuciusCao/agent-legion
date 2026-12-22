"""Final outbound-text safety for ordinary output-validation attribution."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from shared.redaction import SecretRedactor
from worker.upload.result_metadata import MAX_ERROR_MESSAGE_CHARS

logger = logging.getLogger(__name__)

OUTPUT_VALIDATION_REDACTION_FAILED = "Agent output validation failed (redaction failed)"


def output_validation_message(
    mode: str,
    missing: Sequence[str],
    violations: Sequence[str],
    redactor: SecretRedactor,
) -> str:
    """Render only text whose composed and truncated forms contain no secrets."""
    missing_text = f"missing outputs: {', '.join(missing)}" if missing else ""
    violation_text = f"violations: {'; '.join(violations)}" if violations else ""
    sections = (
        (violation_text, missing_text) if mode == "contract" else (missing_text, violation_text)
    )
    details = "; ".join(section for section in sections if section)
    try:
        details = redactor.redact(details)
        message = f"Agent output validation failed (mode={mode}); {details}"
        if any(redactor.spans(message)):
            return OUTPUT_VALIDATION_REDACTION_FAILED
        message = message[:MAX_ERROR_MESSAGE_CHARS]
        if any(redactor.spans(message)):
            return OUTPUT_VALIDATION_REDACTION_FAILED
        return message
    except Exception:
        # #204 broad-except audit: 详情脱敏或组合 guard 任一失败都只降级为固定
        # 占位，不外发 mode/详情或中间文本；扫描、归档和 failed 状态保持。异常可能
        # 携带输入，日志仅记固定事件，不记异常文本或堆栈。
        logger.error("Output-validation message guard failed; using the fixed placeholder")
        return OUTPUT_VALIDATION_REDACTION_FAILED
