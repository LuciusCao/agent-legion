"""Exact dependency declaration and cache identity for Host execution."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from server.app.workflows.python_resource_declarations import python_dependencies_for_node
from shared.material_cache import MaterializeError
from shared.python_dependencies import (
    python_dependency_cache_address,
    validate_python_dependency_files,
)
from shared.resource_manifest import snapshot_python_dependencies


def python_dependency_address(
    pin: Mapping[str, Any], files: list[dict[str, Any]], files_address: str, dependency: Any
) -> tuple[str, dict[str, Any]]:
    resource_id = str(pin["resource_id"])
    try:
        normalized = validate_python_dependency_files(
            dependency, files, f"shared resource {resource_id}"
        )
        address = python_dependency_cache_address(
            str(pin["manifest_hash"]), files_address, normalized
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise MaterializeError(
            f"python dependency validation failed for shared resource {resource_id}"
        ) from exc
    return address, normalized


def execution_python_dependencies(
    run: Mapping[str, Any] | None,
    freeze: Mapping[str, Any],
    job: Mapping[str, Any],
    node_key: str,
) -> dict[str, dict[str, Any]]:
    try:
        snapshot = snapshot_python_dependencies(
            job.get("workflow_definition_snapshot_json"), node_key
        )
        frozen = python_dependencies_for_node(freeze, node_key)
        if run is not None and snapshot != frozen:
            raise ValueError("python dependency declaration differs from the run freeze")
        return frozen if run is not None else snapshot
    except ValueError as exc:
        raise MaterializeError("python dependency declaration is invalid") from exc
