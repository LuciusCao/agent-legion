from __future__ import annotations

from typing import Any

from server.app.workflows.schema import WorkflowDefinitionError


def load_node_memoize(raw_node: dict[str, Any], node_key: str) -> bool:
    value = raw_node.get("memoize", False)
    if not isinstance(value, bool):
        raise WorkflowDefinitionError(f"Node {node_key}.memoize must be a boolean")
    return value
