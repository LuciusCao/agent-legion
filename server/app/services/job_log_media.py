"""Bounded, payload-free image metadata projection for job logs (#1603)."""

from __future__ import annotations

from typing import Any


def image_log_metadata(item: dict[str, Any]) -> str:
    """Project only the image metadata contract, never payload keys."""

    def bounded(key: str, limit: int) -> str:
        value = str(item.get(key) or "")
        return value.replace("\r", "\\r").replace("\n", "\\n")[:limit]

    byte_size = item.get("byteSize")
    if not isinstance(byte_size, int) or isinstance(byte_size, bool) or byte_size < 0:
        byte_size = "unknown"
    return (
        f"[image mediaType={bounded('mediaType', 64)} "
        f"byteSize={byte_size} sha256={bounded('sha256', 64)} "
        f"path={bounded('path', 1024)}]"
    )
