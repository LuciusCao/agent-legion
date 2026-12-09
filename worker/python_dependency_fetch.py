"""Worker claim descriptor checks for pure-Python dependencies."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from shared.python_dependencies import (
    PYTHON_DEPENDENCY_FIELD,
    python_dependency_cache_address,
    validate_python_dependency_files,
)


def validated_dependency(
    pin: Mapping[str, Any],
    files: Sequence[Mapping[str, Any]],
    expected: Mapping[str, Any] | None,
    resource_id: str,
    *,
    import_roots: Iterable[Path] = (),
) -> dict[str, Any] | None:
    claimed = pin.get(PYTHON_DEPENDENCY_FIELD)
    if expected is None:
        if claimed is not None:
            raise ValueError("ordinary resource carries a python dependency")
        return None
    if claimed is None:
        raise ValueError("python dependency descriptor is missing")
    normalized = validate_python_dependency_files(
        claimed, files, f"shared resource {resource_id}", import_roots=import_roots
    )
    if normalized != expected:
        raise ValueError("python dependency descriptor differs from the snapshot")
    return normalized


def dependency_address(
    pin: Mapping[str, Any], files_address: str, dependency: Mapping[str, Any] | None
) -> str:
    if dependency is None:
        return files_address
    return python_dependency_cache_address(str(pin["manifest_hash"]), files_address, dependency)
