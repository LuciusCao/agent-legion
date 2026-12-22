"""Durable raw-scan attestation for ordinary output-validation attribution."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from worker._atomic import atomic_write

logger = logging.getLogger(__name__)

_OUTPUT_VALIDATION_MODES = frozenset({"existence", "contract"})


def attested_output_validation_mode(
    attestation: Path, *, restored: bool, confirmed: bool, mode: str | None
) -> str | None:
    """Return a trusted mode only when fresh and compressed evidence agree."""
    if restored:
        if not confirmed:
            return None
        try:
            payload = json.loads(attestation.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if (
            not isinstance(payload, dict)
            or payload.get("version") != 1
            or payload.get("confirmed") is not True
        ):
            return None
        attested_mode = payload.get("mode")
        if attested_mode is not None and attested_mode not in _OUTPUT_VALIDATION_MODES:
            return None
        if mode not in _OUTPUT_VALIDATION_MODES:
            mode = attested_mode
        if attested_mode is not None and mode != attested_mode:
            return None
    else:
        try:
            content = json.dumps(
                {
                    "version": 1,
                    "confirmed": confirmed,
                    "mode": mode if mode in _OUTPUT_VALIDATION_MODES else None,
                }
            )
            atomic_write(attestation, content)
        except OSError:
            logger.exception("Failed to persist output-validation attestation; using exit")
            return None
    if not confirmed or mode not in _OUTPUT_VALIDATION_MODES:
        return None
    return mode
