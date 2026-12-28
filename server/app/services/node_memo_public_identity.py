"""Canonical pre-authentication public identity values.

Three channels stay independent: this canonical public identity, stored
versioned secret references, and the acquired in-memory token. Canonicalizing
recursively copies every mapping/list so adapters and runtimes never share
mutable nested state with the persisted audit.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def canonical_public_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        canonical: dict[str, Any] = {}
        for key in sorted(value, key=str):
            if not isinstance(key, str):
                raise ValueError("public identity object keys must be strings")
            canonical[key] = canonical_public_value(value[key])
        return canonical
    if isinstance(value, (list, tuple)):
        return [canonical_public_value(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise ValueError(f"public identity requires JSON values, got {type(value).__name__}")
