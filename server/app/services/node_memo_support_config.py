"""Literal, non-timeout config projection proof."""

from __future__ import annotations

import ast

from server.app.services.node_memo_support_ast import dotted, is_ctx, is_runtime, runtime_key
from server.app.services.node_memo_support_io import SupportIO
from server.app.services.runtime_reserved_config import TIMEOUT_KEY


def config_container_kind(node: ast.AST, aliases: dict[str, str]) -> str:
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
    return ""


def config_access_kind(node: ast.AST, aliases: dict[str, str]) -> str:
    if isinstance(node, ast.Subscript) and config_container_kind(node.value, aliases):
        return "subscript"
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and config_container_kind(node.func.value, aliases)
    ):
        return "get"
    return ""


RUNTIME_ALLOW = frozenset({"inputs", "expected_outputs", "node_config", "capability"})


def safe_config_key(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value != TIMEOUT_KEY
    )


class SupportRuntimeGet:
    def arguments(self, item: ast.Call) -> str:
        raise NotImplementedError

    def runtime_get(self, item: ast.Call) -> str:
        if (
            not item.args
            or len(item.args) > 2
            or item.keywords
            or not isinstance(item.args[0], ast.Constant)
            or item.args[0].value not in RUNTIME_ALLOW
        ):
            return "unaccounted_runtime_context"
        if item.args[0].value == "node_config":
            return "unaccounted_config_value"
        return self.arguments(item)


class SupportConfig(SupportRuntimeGet, SupportIO):
    def service_config(self, item: ast.Call) -> str:
        if not self.connection_identity_complete or not self.connection_key:
            return "unaccounted_service_config"
        if len(item.args) + len(item.keywords) != 1:
            return "unaccounted_service_config"
        if item.args:
            section = item.args[0]
        else:
            keyword = item.keywords[0]
            if keyword.arg != "section":
                return "unaccounted_service_config"
            section = keyword.value
        if not isinstance(section, ast.Constant) or section.value != self.connection_key:
            return "unaccounted_service_config"
        return ""

    def config_container_error(self, node: ast.AST) -> str:
        if config_container_kind(node, self.aliases) == "service_config":
            if not isinstance(node, ast.Call):
                return "unaccounted_service_config"
            return self.service_config(node)
        return ""

    def config_access_error(self, node: ast.AST) -> str:
        kind = config_access_kind(node, self.aliases)
        if not kind:
            return "unaccounted_config_value"
        if isinstance(node, ast.Subscript):
            container = node.value
            key = node.slice
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            container = node.func.value
            if not 1 <= len(node.args) <= 2 or node.keywords:
                return "unaccounted_timeout_config"
            key = node.args[0]
        else:
            return "unaccounted_config_value"
        reason = self.config_container_error(container)
        if reason:
            return reason
        return "" if safe_config_key(key) else "unaccounted_timeout_config"

    def config_value(self, node: ast.AST) -> bool:
        return bool(config_access_kind(node, self.aliases)) and not self.config_access_error(node)
