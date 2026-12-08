"""Authoring and frozen projections for pure-Python shared resources."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from server.app.workflows.python_dependency_schema import WorkflowPythonDependency
from server.app.workflows.schema import WorkflowDefinitionError
from shared.python_dependencies import (
    PYTHON_DEPENDENCY_FIELD,
    normalize_python_dependency,
    normalize_shared_resource_entries,
)


class ResourceDeclarations(dict[str, list[str]]):
    def __init__(
        self,
        values: dict[str, list[str]],
        python_dependencies: dict[str, dict[str, dict[str, Any]]],
    ) -> None:
        super().__init__(values)
        self.python_dependencies = python_dependencies


def load_shared_resources(
    raw_node: Mapping[str, Any], node_key: str, node_type: str
) -> tuple[tuple[str, ...], tuple[WorkflowPythonDependency, ...]]:
    try:
        ids, dependencies = normalize_shared_resource_entries(
            raw_node.get("shared_resources"), f"Node {node_key}.shared_resources"
        )
    except ValueError as exc:
        raise WorkflowDefinitionError(str(exc)) from exc
    if ids and node_type != "code":
        raise WorkflowDefinitionError(
            f"Node {node_key}.shared_resources is supported only on Host code nodes"
        )
    return tuple(ids), tuple(
        WorkflowPythonDependency(
            resource_id=resource_id,
            root=dependency["root"],
            imports=tuple(dependency["imports"]),
        )
        for resource_id, dependency in dependencies.items()
    )


def load_shared_resource_fields(
    raw_node: Mapping[str, Any], node_key: str, node_type: str
) -> dict[str, Any]:
    shared_resources, python_dependencies = load_shared_resources(raw_node, node_key, node_type)
    return {
        "shared_resources": shared_resources,
        "python_dependencies": python_dependencies,
    }


def shared_resource_items(node: Any) -> list[str | dict[str, Any]]:
    dependencies = {item.resource_id: item for item in node.python_dependencies}
    items: list[str | dict[str, Any]] = []
    for resource_id in node.shared_resources:
        dependency = dependencies.get(resource_id)
        if dependency is None:
            items.append(resource_id)
        else:
            items.append(
                {
                    "resource_id": resource_id,
                    PYTHON_DEPENDENCY_FIELD: {
                        "root": dependency.root,
                        "imports": list(dependency.imports),
                    },
                }
            )
    return items


def shared_resource_response(node: Any) -> dict[str, Any]:
    return {"shared_resources": shared_resource_items(node)} if node.shared_resources else {}


def validate_definition_shared_resources(definition: Any) -> None:
    for node in definition.nodes.values():
        dependency_ids = [item.resource_id for item in node.python_dependencies]
        if len(set(dependency_ids)) != len(dependency_ids) or not set(dependency_ids).issubset(
            node.shared_resources
        ):
            raise WorkflowDefinitionError(
                f"Node {node.key}.python_dependencies must uniquely reference declared resources"
            )
        load_shared_resources(
            {"shared_resources": shared_resource_items(node)}, node.key, node.node_type
        )


def declarations_for(definition: Any) -> ResourceDeclarations:
    nodes: dict[str, list[str]] = {}
    dependencies: dict[str, dict[str, dict[str, Any]]] = {}
    for node in definition.executable_nodes.values():
        if node.shared_resources:
            nodes[node.key] = list(node.shared_resources)
        if node.python_dependencies:
            dependencies[node.key] = {
                item.resource_id: {"root": item.root, "imports": list(item.imports)}
                for item in node.python_dependencies
            }
    return ResourceDeclarations(nodes, dependencies)


def declared_python_dependencies(declarations: Any) -> dict[str, dict[str, dict[str, Any]]]:
    return getattr(declarations, "python_dependencies", {})


def python_dependencies_for_node(
    freeze: Mapping[str, Any], node_key: str
) -> dict[str, dict[str, Any]]:
    declarations = freeze.get("python_dependencies", {})
    if not isinstance(declarations, Mapping):
        raise ValueError("frozen python dependency declarations are invalid")
    raw = declarations.get(node_key, {})
    if not isinstance(raw, Mapping):
        raise ValueError("frozen python dependency declaration is invalid")
    nodes = freeze.get("nodes")
    node_ids = nodes.get(node_key, []) if isinstance(nodes, Mapping) else []
    return {
        str(resource_id): normalize_python_dependency(dependency, "frozen shared resource")
        for resource_id, dependency in raw.items()
        if resource_id in node_ids
    }


def dependency_eligibility_identity(
    freeze: Mapping[str, Any], node_key: str
) -> dict[str, dict[str, Any]]:
    dependencies = python_dependencies_for_node(freeze, node_key)
    pins = freeze.get("pins")
    by_id = {str(pin.get("resource_id")): pin for pin in pins or [] if isinstance(pin, Mapping)}
    identity: dict[str, dict[str, Any]] = {}
    for resource_id, dependency in dependencies.items():
        pin = by_id.get(resource_id)
        manifest_hash = str(pin.get("manifest_hash") or "") if pin is not None else ""
        if not manifest_hash:
            raise ValueError("python dependency pin is missing its exact manifest hash")
        identity[resource_id] = {**dependency, "manifest_hash": manifest_hash}
    return identity
