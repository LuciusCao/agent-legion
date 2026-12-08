"""Snapshot declaration comparison for workflow upgrade guards."""

from __future__ import annotations

import json
from collections.abc import Mapping

from shared.python_dependencies import normalize_shared_resource_entries


def declarations_from_snapshot(snapshot: str) -> dict[str, frozenset[str]]:
    if not snapshot:
        return {}
    payload = json.loads(snapshot)
    if not isinstance(payload, Mapping):
        raise ValueError("workflow snapshot must be a mapping")
    nodes = payload.get("nodes")
    if nodes is None:
        return {}
    if not isinstance(nodes, Mapping):
        raise ValueError("workflow snapshot nodes must be a mapping")
    declarations: dict[str, frozenset[str]] = {}
    for key, node in nodes.items():
        if not isinstance(node, Mapping):
            raise ValueError("workflow snapshot node must be a mapping")
        resource_ids, dependencies = normalize_shared_resource_entries(
            node.get("shared_resources") or [], "workflow"
        )
        if resource_ids:
            declarations[str(key)] = frozenset(
                resource_id
                if resource_id not in dependencies
                else json.dumps(
                    {
                        "resource_id": resource_id,
                        "python_dependency": dependencies[resource_id],
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                )
                for resource_id in resource_ids
            )
    return declarations
