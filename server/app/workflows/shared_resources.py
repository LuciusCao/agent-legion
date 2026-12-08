"""Stable shared-resource declarations and run-pin projections (#1553 M43)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from server.app.workflows.python_resource_declarations import (
    declarations_for as declarations_for,
)
from server.app.workflows.python_resource_declarations import (
    load_shared_resources as load_shared_resources,
)
from server.app.workflows.python_resource_declarations import (
    validate_definition_shared_resources as validate_definition_shared_resources,
)
from shared.python_dependencies import validate_python_dependency_files


def _parse_object(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    try:
        loaded = json.loads(str(value or "{}"))
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def make_resource_freeze(
    nodes: Mapping[str, list[str]],
    pins: list[dict[str, Any]],
    *,
    python_dependencies: Mapping[str, Mapping[str, Mapping[str, Any]]] | None = None,
) -> dict[str, Any]:
    by_id = {str(pin["resource_id"]): pin for pin in pins}
    if set(by_id) != {resource_id for ids in nodes.values() for resource_id in ids}:
        raise ValueError("shared resource freeze does not cover the workflow declarations")
    frozen_dependencies: dict[str, dict[str, Any]] = {}
    for node_key, declarations in (python_dependencies or {}).items():
        node_ids = nodes.get(node_key)
        if not isinstance(node_ids, list):
            raise ValueError("python dependency declaration has no shared resource node")
        validated = {
            resource_id: validate_python_dependency_files(
                dependency, by_id[resource_id]["files"], f"Node {node_key}"
            )
            for resource_id, dependency in declarations.items()
            if resource_id in by_id
        }
        if set(validated) != set(declarations) or not set(validated).issubset(node_ids):
            raise ValueError("python dependency declaration does not match shared resource pins")
        if validated:
            frozen_dependencies[node_key] = validated
    bindings = {
        resource_id: {
            "version_id": str(by_id[resource_id]["version_id"]),
            "manifest_hash": str(by_id[resource_id]["manifest_hash"]),
            "binding_revision": int(by_id[resource_id]["binding_revision"]),
        }
        for resource_id in sorted(by_id)
    }
    digest_document: dict[str, Any] = {"nodes": nodes, "bindings": bindings}
    if frozen_dependencies:
        digest_document["python_dependencies"] = frozen_dependencies
    digest = json.dumps(
        digest_document,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return {
        "pins_hash": hashlib.sha256(digest).hexdigest(),
        "nodes": {key: list(ids) for key, ids in nodes.items()},
        **({"python_dependencies": frozen_dependencies} if frozen_dependencies else {}),
        "pins": sorted(pins, key=lambda pin: str(pin["resource_id"])),
    }


def resource_freeze_from_run(run: Mapping[str, Any] | None) -> dict[str, Any]:
    if run is None:
        return {}
    pins = _parse_object(run.get("frozen_pins_json"))
    freeze = pins.get("shared_resources")
    return dict(freeze) if isinstance(freeze, Mapping) else {}


def resource_pins_hash(freeze: Mapping[str, Any]) -> str:
    return str(freeze.get("pins_hash") or "")


def resource_ids_for_node(freeze: Mapping[str, Any], node_key: str) -> set[str]:
    nodes = freeze.get("nodes")
    ids = nodes.get(node_key) if isinstance(nodes, Mapping) else None
    if not isinstance(ids, list):
        return set()
    return {str(resource_id) for resource_id in ids}


def public_resource_pins(pins: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """API-safe source/version/file view; internal selection and object ids stay out."""
    return [
        {
            key: value
            for key, value in {
                "resource_id": str(pin["resource_id"]),
                "name": str(pin.get("name") or ""),
                "version": int(pin["version"]),
                "manifest_hash": str(pin["manifest_hash"]),
                "source": pin["source"],
                "files": [
                    {
                        "path": str(file["path"]),
                        "sha256": str(file["sha256"]),
                        "size_bytes": int(file["size_bytes"]),
                        "content_type": str(file["content_type"]),
                    }
                    for file in pin["files"]
                ],
            }.items()
        }
        for pin in sorted(pins, key=lambda item: str(item["resource_id"]))
    ]


def public_resources_from_run(run: Mapping[str, Any]) -> list[dict[str, Any]]:
    freeze = resource_freeze_from_run(run)
    pins = freeze.get("pins")
    if not isinstance(pins, list):
        return []
    return public_resource_pins([pin for pin in pins if isinstance(pin, Mapping)])


def without_internal_pins(run: Mapping[str, Any]) -> dict[str, Any]:
    pins = _parse_object(run.get("frozen_pins_json"))
    pins.pop("shared_resources", None)
    return pins
