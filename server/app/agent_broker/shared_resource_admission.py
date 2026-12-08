"""Protocol admission for resource-bearing code candidates."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from shared.protocol import PYTHON_DEPENDENCY_PROTOCOL_VERSION, SHARED_RESOURCE_PROTOCOL_VERSION
from shared.resource_manifest import claim_python_dependencies, claim_resource_ids


def shared_resource_admission_reason(
    manifest: Mapping[str, Any], snapshot: Any, protocol_version: int
) -> str | None:
    try:
        resource_ids = claim_resource_ids(manifest, snapshot)
        python_dependencies = claim_python_dependencies(manifest, snapshot)
    except ValueError:
        return "shared_resource_declaration_invalid"
    if resource_ids and protocol_version < SHARED_RESOURCE_PROTOCOL_VERSION:
        return "shared_resource_protocol_too_old"
    if python_dependencies and protocol_version < PYTHON_DEPENDENCY_PROTOCOL_VERSION:
        return "python_dependency_protocol_too_old"
    return None
