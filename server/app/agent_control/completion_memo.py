from __future__ import annotations

from typing import Any


def reported_remote_landing_names(
    outcome: Any, expected: tuple[str, ...], cancelled: bool
) -> tuple[str, ...]:
    if cancelled:
        return ()
    return tuple(
        name
        for name, ref in outcome.output_artifacts.items()
        if isinstance(ref, dict) and name in expected
    )
