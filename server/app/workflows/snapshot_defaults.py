from __future__ import annotations

from typing import Any

from server.app.workflows import agent_material


def strip_optional_node_defaults(raw_node: dict[str, Any]) -> None:
    if not raw_node["shared_resources"]:
        raw_node.pop("shared_resources")
    if not raw_node["memoize"]:
        raw_node.pop("memoize")
    if not raw_node["memoize_external_compute"]:
        raw_node.pop("memoize_external_compute")
    if not raw_node["on_failure"]:
        raw_node.pop("on_failure")
    if not raw_node["failure_default"]:
        raw_node.pop("failure_default")
    agent_material.strip_material_snapshot(raw_node)
