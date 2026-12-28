from __future__ import annotations

from typing import Any

from server.app.workflows.schema import WorkflowDefinitionError


def load_node_memo_fields(raw_node: dict[str, Any], node_key: str) -> dict[str, bool]:
    values: dict[str, bool] = {}
    for field in ("memoize", "memoize_external_compute"):
        value = raw_node.get(field, False)
        if not isinstance(value, bool):
            raise WorkflowDefinitionError(f"Node {node_key}.{field} must be a boolean")
        values[field] = value
    return values
