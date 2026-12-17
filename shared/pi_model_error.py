"""Model-call failure detection for Pi ``--mode json`` event streams.

Pi can exit with code 0 even when the upstream model request fails (e.g. a
400 from the provider). Lives in ``shared/`` because both the Host
(``server/app/workflows/pi_protocol.py`` re-exports both names) and the
Agent Worker upload pipeline consume it.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# 无 errorMessage 时代表模型调用已成功返回的停止原因：清除此前的瞬态错误。
_RECOVERED_STOP_REASONS = ("stop", "toolUse", "length")
_PROVIDER_AUTH_STATUS_RE = re.compile(r"\b(?:HTTP\s+401|code\s*=\s*401)\b", re.IGNORECASE)
_PROVIDER_API_KEY_AUTH_RE = re.compile(
    r"\b(?:(?:disabled|invalid|revoked)\s+api[ _-]?key"
    r"|api[ _-]?key\s+(?:(?:is|was|has\s+been|had\s+been)\s+)?"
    r"(?:disabled|invalid|revoked))\b",
    re.IGNORECASE,
)


def is_provider_auth_error(message: str | None) -> bool:
    """Recognize explicit HTTP and adjacent API-key auth signatures."""
    if not message or not message.startswith("provider call failed"):
        return False
    return bool(
        _PROVIDER_AUTH_STATUS_RE.search(message) or _PROVIDER_API_KEY_AUTH_RE.search(message)
    )


def model_error_for_exit(
    exit_code: int, message: str | None, *, agent_end_confirmed: bool = False
) -> str | None:
    """Use exit-0 errors, Provider auth errors, or confirmed terminal exit-1 errors."""
    if exit_code == 0 or (
        exit_code == 1 and (is_provider_auth_error(message) or agent_end_confirmed)
    ):
        return message
    return None


def fold_model_error(event: dict[str, Any], last_error: str | None) -> str | None:
    """Fold one parsed Pi event into the running model-error state.

    An assistant message carrying ``errorMessage`` sets the error; a later
    assistant message ending with ``stopReason`` ``stop``/``toolUse``/``length``
    clears it (Pi auto-retries transient failures, so only an unrecovered
    error counts). ``length`` (#952) is a call that returned successfully but
    hit the per-call output limit — the model call itself recovered, so a
    stale transient error before it must not survive (output truncation is
    attributed separately by ``shared/output_truncation.py``). Returns the
    updated state.
    """
    messages: list[dict[str, Any]] = []
    # message_start / message_end / turn_end wrap the assistant msg
    msg = event.get("message") or {}
    if not isinstance(msg, dict):
        turn_end = event.get("turn_end") or {}
        msg = turn_end.get("message") if isinstance(turn_end, dict) else {}
    if isinstance(msg, dict):
        messages.append(msg)

    # message_update events nest under assistantMessageEvent
    assistant_event = event.get("assistantMessageEvent") or {}
    if isinstance(assistant_event, dict):
        nested = assistant_event.get("message") or {}
        if isinstance(nested, dict):
            messages.append(nested)

    for msg in messages:
        if msg.get("errorMessage"):
            last_error = str(msg["errorMessage"])
        elif msg.get("stopReason") in _RECOVERED_STOP_REASONS:
            last_error = None
    return last_error


def detect_model_error(events_file: Path) -> str | None:
    """Scan Pi JSONL events for model-call failures reported by the CLI.

    The events file contains assistant messages whose ``stopReason`` is
    ``error`` and which carry an ``errorMessage``. Detecting this prevents
    us from reporting a misleading "Missing outputs" error when the agent
    never had a chance to run.

    Pi auto-retries transient failures (e.g. "terminated"), so an error only
    counts when no later assistant message succeeds; recovered retries pass.
    """
    if not events_file.is_file():
        return None
    last_error: str | None = None
    try:
        with events_file.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                last_error = fold_model_error(event, last_error)
    except Exception:
        logger.debug("Failed to scan Pi events for model errors: %s", events_file, exc_info=True)
        return None
    return last_error
