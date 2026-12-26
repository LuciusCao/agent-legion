from __future__ import annotations

from typing import Any

from server.app.workflows.schema import WorkflowDefinitionError, WorkflowTerminal


def load_node_terminal(raw_node: dict[str, Any], node_key: str) -> WorkflowTerminal | None:
    raw_terminal = raw_node.get("terminal")
    if raw_terminal is None:
        return None
    if not isinstance(raw_terminal, dict):
        raise WorkflowDefinitionError(f"Node {node_key}.terminal must be a mapping")
    outcome = raw_terminal.get("outcome")
    if not isinstance(outcome, str) or not outcome:
        raise WorkflowDefinitionError(f"Node {node_key}.terminal.outcome is required")
    return WorkflowTerminal(outcome=outcome)
