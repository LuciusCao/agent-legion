"""Start-only run_expansion declaration parsing and exact-output validation."""

from __future__ import annotations

from typing import Any

from server.app.services.job_errors import InvalidOperationError
from server.app.workflows.schema import (
    WorkflowDefinitionError,
    WorkflowNode,
    WorkflowRunExpansion,
    WorkflowStartOptions,
    WorkflowTextInput,
)
from server.app.workflows.start_text_input import load_text_input


def _parse(raw: Any, node_key: str) -> WorkflowRunExpansion | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) != {"node", "artifact"}:
        raise WorkflowDefinitionError(
            f"Start node {node_key}.run_expansion must contain exactly node and artifact"
        )
    node = raw.get("node")
    artifact = raw.get("artifact")
    if (
        not isinstance(node, str)
        or not node.strip()
        or not isinstance(artifact, str)
        or not artifact.strip()
    ):
        raise WorkflowDefinitionError(
            f"Start node {node_key}.run_expansion node/artifact must be non-empty strings"
        )
    return WorkflowRunExpansion(node=node, artifact=artifact)


def load_start_run_expansion(raw_node: dict[str, Any], node_key: str) -> WorkflowTextInput | None:
    """Load the expansion-only text-input subclass without changing legacy snapshots."""
    raw_text_input = raw_node.get("text_input")
    raw_expansion = raw_node.get("run_expansion")
    if isinstance(raw_text_input, dict) and "run_expansion" in raw_text_input:
        if raw_expansion is not None:
            raise WorkflowDefinitionError(f"Start node {node_key} declares run_expansion twice")
        raw_expansion = raw_text_input["run_expansion"]
        raw_text_input = {
            key: value for key, value in raw_text_input.items() if key != "run_expansion"
        }
    text_input = load_text_input(raw_text_input, node_key)
    expansion = _parse(raw_expansion, node_key)
    if expansion is None:
        return text_input
    base = text_input or WorkflowTextInput()
    return WorkflowStartOptions(
        label=base.label,
        filename=base.filename,
        template=base.template,
        run_expansion=expansion,
    )


def expansion_item_title(item: dict[str, Any], index: int) -> str:
    title = item.get("title", f"{item.get('source_job_id', '')[-12:]} · item {index + 1}")
    if not isinstance(title, str) or not title.strip():
        raise InvalidOperationError(f"run item {index} title must be a non-empty string")
    if len(title) > 200 or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in title):
        raise InvalidOperationError(
            f"run item {index} title must be at most 200 characters with no control characters"
        )
    return title


def public_config_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Runtime-form schema without credential-bearing or vault-reference fields."""
    if not schema:
        return {}
    raw_properties = schema.get("properties")
    properties = raw_properties if isinstance(raw_properties, dict) else {}
    visible = {
        name: dict(prop)
        for name, prop in properties.items()
        if isinstance(prop, dict) and not prop.get("secret") and not prop.get("secret_ref")
    }
    projected = {key: schema[key] for key in ("type",) if key in schema}
    projected["properties"] = visible
    if "required" in schema:
        projected["required"] = [name for name in schema["required"] if name in visible]
    return projected


def validate_start_run_expansion(nodes: dict[str, WorkflowNode], start_key: str) -> None:
    expansion = nodes[start_key].run_expansion
    if expansion is None:
        return
    planning_node = nodes.get(expansion.node)
    if planning_node is None or planning_node.node_type not in ("code", "agent"):
        raise WorkflowDefinitionError(
            f"Start node {start_key}.run_expansion.node must name an executable node"
        )
    if expansion.artifact not in planning_node.outputs:
        raise WorkflowDefinitionError(
            f"Start node {start_key}.run_expansion.artifact must be an exact output "
            f"of node {expansion.node!r}"
        )
