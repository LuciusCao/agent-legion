"""Materialize the single declared Agent material without persisting its path."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from shared.material_cache import (
    MATERIAL_DOWNLOAD_KEY,
    MATERIAL_MANIFEST_KEY,
    MATERIAL_PATH_PLACEHOLDER,
    MaterializeError,
)
from worker.material_fetch import materialize_claim_material

_IDENTITY_FIELDS = (
    "material_id",
    "filename",
    "content_type",
    "size_bytes",
    "content_hash",
    "upload_generation",
)


def prepare_agent_material(manifest: Mapping[str, Any], execution_dir: Path) -> str | None:
    if MATERIAL_MANIFEST_KEY not in manifest:
        if MATERIAL_DOWNLOAD_KEY in manifest:
            raise MaterializeError("Agent material download has no matching declaration")
        return None
    declared = manifest.get(MATERIAL_MANIFEST_KEY)
    descriptor = manifest.get(MATERIAL_DOWNLOAD_KEY)
    if not isinstance(declared, Mapping) or not isinstance(descriptor, Mapping):
        raise MaterializeError("Agent material declaration/download descriptor is incomplete")
    try:
        if int(declared["version"]) != 1:
            raise ValueError("unsupported version")
        if len(str(declared["sha256"])) != 64:
            raise ValueError("invalid sha256")
        int(declared["sha256"], 16)
    except (KeyError, TypeError, ValueError) as exc:
        raise MaterializeError("Agent material declaration is malformed") from exc
    for key in _IDENTITY_FIELDS:
        if descriptor.get(key) != declared.get(key):
            raise MaterializeError(
                f"Agent material identity changed after dispatch ({key}); refusing to execute"
            )
    block = materialize_claim_material({"runtime_context": {"material": descriptor}}, execution_dir)
    if block is None:
        raise MaterializeError("Agent material download did not resolve to a material")
    return str(block["path"])


def validate_agent_material_command(manifest: Mapping[str, Any], command: list[str]) -> None:
    declared = MATERIAL_MANIFEST_KEY in manifest
    flagged = "--material" in command
    if declared != flagged:
        raise MaterializeError("Agent material declaration and velites command disagree")
    if any(MATERIAL_PATH_PLACEHOLDER in part for part in command):
        raise MaterializeError("Agent material path was not substituted before execution")
