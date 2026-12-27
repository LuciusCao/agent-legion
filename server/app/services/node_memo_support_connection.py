"""Public connection-field proof with acquired-material closure."""

from __future__ import annotations

import ast

from server.app.services.node_memo_support_ast import dotted, is_ctx, is_runtime, runtime_key
from server.app.services.node_memo_support_io import SupportIO
from server.app.services.runtime_reserved_config import TIMEOUT_KEY

_PUBLIC_CONNECTION_FIELDS = frozenset(
    {"base_url", "app_id", "login_url", "auth_url", "token_url", "client_params", "nonce"}
)
_SENSITIVE_PARTS = (
    "token",
    "secret",
    "password",
    "session",
    "credential",
    "authorization",
    "private_key",
    "api_key",
    "uname",
    "passwd",
)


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


def _sensitive_key(node: ast.AST) -> bool:
    if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
        return True
    key = node.value.lower()
    return any(part in key for part in _SENSITIVE_PARTS)


class SupportConnection(SupportIO):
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

    def nested_connection_error(self, node: ast.AST) -> str:
        if not self.connection_identity_complete:
            return "unaccounted_connection_material"
        if isinstance(node, ast.Subscript):
            inner = node.value
            key = node.slice
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            inner = node.func.value
            if not 1 <= len(node.args) <= 2 or node.keywords:
                return "unaccounted_connection_material"
            key = node.args[0]
        else:
            return "unaccounted_connection_material"
        container = connection_mapping_container(inner, self.aliases)
        if container is None:
            return "unaccounted_connection_material"
        reason = self.config_container_error(container)
        if reason:
            return reason
        if not isinstance(key, ast.Constant) or key.value not in _PUBLIC_CONNECTION_FIELDS:
            return "unaccounted_connection_material"
        return ""

    def config_access_error(self, node: ast.AST) -> str:
        kind = config_access_kind(node, self.aliases)
        if kind.startswith("nested"):
            return self.nested_connection_error(node)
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
        if isinstance(key, ast.Constant) and key.value == "connection_config":
            return "unaccounted_connection_material"
        if not safe_config_key(key):
            return "unaccounted_timeout_config"
        assert isinstance(key, ast.Constant)
        if config_container_kind(container, self.aliases) == "service_config":
            if key.value not in _PUBLIC_CONNECTION_FIELDS:
                return "unaccounted_connection_material"
            return ""
        if _sensitive_key(key) and key.value not in _PUBLIC_CONNECTION_FIELDS:
            return "unaccounted_connection_material"
        return ""
