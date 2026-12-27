"""Origin-aware connection-value projection and observation proof."""

from __future__ import annotations

import ast

from server.app.services.node_memo_support_ast import dotted, is_ctx, is_runtime, runtime_key
from server.app.services.node_memo_support_io import SupportIO
from server.app.services.runtime_reserved_config import TIMEOUT_KEY


def config_container_kind(node: ast.AST, aliases: dict[str, str]) -> str:
    if (
        isinstance(node, ast.Subscript)
        and config_container_kind(node.value, aliases) == "service_config"
    ):
        return "service_config"
    if isinstance(node, ast.Attribute) and is_ctx(node.value, aliases) and node.attr == "config":
        return "node_config"
    if runtime_key(node, aliases) == "node_config":
        return "node_config"
    if isinstance(node, ast.Call):
        if dotted(node.func, aliases) == "ctx.service_config":
            return "service_config"
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and is_runtime(node.func.value, aliases)
            and len(node.args) == 1
            and not node.keywords
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "node_config"
        ):
            return "node_config"
        if isinstance(node.func, ast.Attribute) and node.func.attr == "get":
            return config_container_kind(node.func.value, aliases)
    return ""


def _projection(node: ast.AST, aliases: dict[str, str]) -> tuple[ast.AST, ast.AST] | None:
    if isinstance(node, ast.Subscript) and config_container_kind(node.value, aliases):
        return node.value, node.slice
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and config_container_kind(node.func.value, aliases)
        and node.args
    ):
        return node.func.value, node.args[0]
    return None


def connection_mapping_container(node: ast.AST, aliases: dict[str, str]) -> ast.AST | None:
    projection = _projection(node, aliases)
    if projection is None:
        return None
    container, key = projection
    if isinstance(key, ast.Constant) and key.value == "connection_config":
        return container
    return None


def config_access_kind(node: ast.AST, aliases: dict[str, str]) -> str:
    if isinstance(node, ast.Subscript):
        if config_container_kind(node.value, aliases):
            return "subscript"
        if connection_mapping_container(node.value, aliases) is not None:
            return "nested"
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
    ):
        if config_container_kind(node.func.value, aliases):
            return "get"
        if connection_mapping_container(node.func.value, aliases) is not None:
            return "nested_get"
    return ""


def safe_config_key(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value != TIMEOUT_KEY
    )


class SupportOrigin(SupportIO):
    def is_connection_projection(self, node: ast.AST) -> bool:
        return config_access_kind(node, self.aliases).startswith("nested") or (
            config_container_kind(node, self.aliases) == "service_config"
        )

    def track_connection_value(self, name: str, value: ast.AST) -> None:
        if self.is_connection_projection(value) or (
            isinstance(value, ast.Name) and value.id in self.connection_values
        ):
            self.connection_values.add(name)
        else:
            self.connection_values.discard(name)

    def connection_call_observation(self, item: ast.Call, method: str) -> bool:
        operation = method.rpartition(".")[2]
        if (
            operation == "get"
            and isinstance(item.func, ast.Attribute)
            and isinstance(item.func.value, ast.Call)
            and dotted(item.func.value.func, self.aliases) == "ctx.service_config"
        ):
            return False
        if operation not in {
            "dict",
            "list",
            "tuple",
            "sorted",
            "min",
            "max",
            "enumerate",
            "zip",
            "items",
            "keys",
            "values",
            "get",
            "dumps",
        }:
            return False
        if any(
            (isinstance(arg, ast.Name) and arg.id in self.connection_values)
            or self.is_connection_projection(arg)
            for arg in item.args
        ):
            return True
        return isinstance(item.func, ast.Attribute) and (
            (isinstance(item.func.value, ast.Name) and item.func.value.id in self.connection_values)
            or self.is_connection_projection(item.func.value)
        )
