"""Readable, cross-platform-safe job directories for new release packages."""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Iterable
from typing import Any

from server.app.services.job_artifact_names import MAX_ARTIFACT_NAME_SEGMENT_BYTES

MAX_RELEASE_JOB_DIRECTORY_BYTES = MAX_ARTIFACT_NAME_SEGMENT_BYTES
_ARCHIVE_ROOT_NAMES = frozenset({"manifest.json"})
_WINDOWS_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CLOCK$", "CONIN$", "CONOUT$"}
    | {f"COM{index}" for index in range(1, 10)}
    | {f"LPT{index}" for index in range(1, 10)}
)
_WINDOWS_UNSAFE = frozenset('<>:"/\\|?*')


def _collision_key(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold().rstrip(" .")


def _windows_reserved(value: str) -> bool:
    return value.split(".", 1)[0].rstrip(" ").upper() in _WINDOWS_RESERVED_STEMS


def _truncate_utf8(value: str, max_bytes: int) -> str:
    encoded = value.encode("utf-8")
    if len(encoded) <= max_bytes:
        return value
    return encoded[:max_bytes].decode("utf-8", errors="ignore").rstrip(" .")


def _safe_component(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).strip()
    cleaned = "".join(
        "_" if char in _WINDOWS_UNSAFE or unicodedata.category(char).startswith("C") else char
        for char in normalized
    ).strip()
    cleaned = cleaned.rstrip(" .")
    if cleaned in {"", ".", ".."}:
        return ""
    if _windows_reserved(cleaned):
        cleaned = f"_{cleaned}"
    cleaned = _truncate_utf8(cleaned, MAX_RELEASE_JOB_DIRECTORY_BYTES)
    if _windows_reserved(cleaned):
        cleaned = f"_{cleaned}"
    return cleaned


def _with_suffix(base: str, suffix: str) -> str:
    base_bytes = MAX_RELEASE_JOB_DIRECTORY_BYTES - len(suffix.encode("utf-8"))
    return f"{_truncate_utf8(base, base_bytes)}{suffix}"


def _suffixed(base: str, job_id: str, used: set[str]) -> str:
    digest = hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:8]
    serial = 1
    while True:
        suffix = f"~{digest}" if serial == 1 else f"~{digest}-{serial}"
        candidate = _with_suffix(base, suffix)
        if _collision_key(candidate) not in used:
            return candidate
        serial += 1


def release_job_directory_names(jobs: Iterable[dict[str, Any]]) -> dict[str, str]:
    """Allocate deterministic names from frozen job rows without filesystem collisions."""
    used = {_collision_key(name) for name in _ARCHIVE_ROOT_NAMES}
    allocated: dict[str, str] = {}
    for job in sorted(jobs, key=lambda row: str(row["id"])):
        job_id = str(job["id"])
        base = _safe_component(str(job.get("title") or "")) or _safe_component(job_id) or "job"
        candidate = base
        if _collision_key(candidate) in used:
            candidate = _suffixed(base, job_id, used)
        used.add(_collision_key(candidate))
        allocated[job_id] = candidate
    return allocated
