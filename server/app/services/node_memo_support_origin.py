"""Origin-aware connection-value projection and observation proof."""

from __future__ import annotations

import ast
from dataclasses import dataclass

from server.app.services.node_memo_support_ast import dotted, is_ctx, is_runtime, runtime_key
from server.app.services.node_memo_support_io import SupportIO
from server.app.services.runtime_reserved_config import TIMEOUT_KEY


@dataclass(frozen=True)
class ConfigPath:
    root: str
    node: ast.AST
    keys: tuple[str, ...]


def _config_root(node: ast.AST, aliases: dict[str, str]) -> ConfigPath | None:
    if isinstance(node, ast.Attribute) and is_ctx(node.value, aliases) and node.attr == "config":
        return ConfigPath("node_config", node, ())
    if runtime_key(node, aliases) == "node_config":
        return ConfigPath("node_config", node, ())
    if isinstance(node, ast.Call):
        if dotted(node.func, aliases) == "ctx.service_config":
            return ConfigPath("service_config", node, ())
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and is_runtime(node.func.value, aliases)
            and len(node.args) == 1
            and not node.keywords
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "node_config"
        ):
            return ConfigPath("node_config", node, ())
    return None


def _literal_default(node: ast.AST) -> bool:
    try:
        ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError):
        return False
    return True


def config_projection_path(node: ast.AST, aliases: dict[str, str]) -> ConfigPath:
    root = _config_root(node, aliases)
    if root is not None:
        return root
    key: ast.AST | None = None
    if isinstance(node, ast.Subscript):
        parent = config_projection_path(node.value, aliases)
        key = node.slice
    elif (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
    ):
        parent = config_projection_path(node.func.value, aliases)
        if (
            not 1 <= len(node.args) <= 2
            or node.keywords
            or any(not _literal_default(value) for value in node.args[1:])
        ):
            return ConfigPath("", node, ())
        key = node.args[0]
    else:
        return ConfigPath("", node, ())
    if parent.root and isinstance(key, ast.Constant) and isinstance(key.value, str):
        return ConfigPath(parent.root, parent.node, (*parent.keys, key.value))
    return ConfigPath("", node, ())


def config_container_kind(node: ast.AST, aliases: dict[str, str]) -> str:
    return config_projection_path(node, aliases).root


def config_access_kind(node: ast.AST, aliases: dict[str, str]) -> str:
    path = config_projection_path(node, aliases)
    parent = ConfigPath("", node, ())
    if isinstance(node, ast.Subscript):
        parent = config_projection_path(node.value, aliases)
    elif (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
    ):
        parent = config_projection_path(node.func.value, aliases)
    if not parent.root:
        return ""
    keys = path.keys if path.root else parent.keys
    if keys and keys[0] == "connection_config":
        return "nested_get" if isinstance(node, ast.Call) else "nested"
    if path.root and not path.keys:
        return ""
    return "get" if isinstance(node, ast.Call) else "subscript"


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
        if config_access_kind(item, self.aliases):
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
