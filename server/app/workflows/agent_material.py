"""Declaration rules for one start-input material consumed by a velites Agent."""

from __future__ import annotations

from typing import Any

from server.app.workflows.approval_node import validate_approval_edges
from server.app.workflows.schema import WorkflowDefinitionError, WorkflowEdge, WorkflowNode
from shared.material_cache import (
    MATERIAL_DOWNLOAD_KEY,
    MATERIAL_MANIFEST_KEY,
    MATERIAL_PATH_PLACEHOLDER,
)

__all__ = [
    "MATERIAL_DOWNLOAD_KEY",
    "MATERIAL_MANIFEST_KEY",
    "MATERIAL_PATH_PLACEHOLDER",
    "load_material_declaration",
    "material_prompt_lines",
    "strip_material_snapshot",
    "validate_workflow_nodes",
]


def load_material_declaration(raw_node: dict[str, Any], node_key: str, node_type: str) -> bool:
    value = raw_node.get("material", False)
    if not isinstance(value, bool):
        raise WorkflowDefinitionError(f"Node {node_key}.material must be a boolean")
    if value and node_type != "agent":
        raise WorkflowDefinitionError(f"Node {node_key}.material is only valid on an agent node")
    return value


def strip_material_snapshot(node: dict[str, Any]) -> None:
    if not node["material"]:
        node.pop("material")


def material_prompt_lines(manifest: dict[str, Any]) -> list[str]:
    material = manifest.get(MATERIAL_MANIFEST_KEY)
    if material is None:
        return []
    lines = [
        "",
        "Declared material input (read-only local file; bytes are not inlined):",
        f"- material_id: {material['material_id']}",
        f"- filename: {material['filename']}",
        f"- content_type: {material['content_type']}",
        f"- size_bytes: {material['size_bytes']}",
        f"- sha256: {material['sha256']}",
        f"- path: {MATERIAL_PATH_PLACEHOLDER}",
    ]
    if "read_media" in manifest.get("tools", []):
        lines.extend(
            [
                "For PNG/JPEG visual inspection, you must use read_media with the exact declared "
                "material path above.",
                "For other content, use read or bash when enabled; no other cache entry is readable.",
            ]
        )
    else:
        lines.append("Read this file with the read or bash tool; no other cache entry is readable.")
    return lines


def validate_material_declarations(
    nodes: dict[str, WorkflowNode], edges: list[WorkflowEdge]
) -> None:
    start = next((node for node in nodes.values() if node.node_type == "start"), None)
    if start is None:
        return
    direct_targets = {edge.target for edge in edges if edge.source == start.key}
    for node in nodes.values():
        if not node.material:
            continue
        if node.execution.runtime != "velites":
            raise WorkflowDefinitionError(
                f"Node {node.key}.material requires execution.runtime: velites"
            )
        if node.key not in direct_targets:
            raise WorkflowDefinitionError(
                f"Node {node.key}.material requires a direct edge from start node {start.key!r}"
            )
        if "material" not in start.accepted_item_types:
            raise WorkflowDefinitionError(
                f"Node {node.key}.material requires start node {start.key!r}"
                " to accept material items"
            )


def validate_workflow_nodes(nodes: dict[str, WorkflowNode], edges: list[WorkflowEdge]) -> None:
    validate_approval_edges(nodes, edges)
    validate_material_declarations(nodes, edges)
