"""Public connection-field proof with acquired-material closure."""

from __future__ import annotations

import ast

from server.app.services.node_memo_support_ast import dotted
from server.app.services.node_memo_support_origin import (
    SupportOrigin,
    config_access_kind,
    config_container_kind,
    config_projection_path,
    safe_config_key,
)

PUBLIC_CONNECTION_FIELDS = frozenset({"base_url", "app_id", "login_url", "auth_url", "token_url"})


def invalid_public_connection_fields(config: dict[str, object]) -> frozenset[str]:
    return frozenset(
        key
        for key in PUBLIC_CONNECTION_FIELDS
        if key in config and not isinstance(config[key], str)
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


def _sensitive_key(node: ast.AST) -> bool:
    if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
        return True
    key = node.value.lower()
    return any(part in key for part in _SENSITIVE_PARTS)


class SupportConnection(SupportOrigin):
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
        if isinstance(node, ast.Call) and dotted(node.func, self.aliases) == "ctx.service_config":
            return self.service_config(node)
        return ""

    def nested_connection_error(self, node: ast.AST) -> str:
        if not self.connection_identity_complete:
            return "unaccounted_connection_material"
        if isinstance(node, ast.Subscript):
            key = node.slice
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if not 1 <= len(node.args) <= 2 or node.keywords:
                return "unaccounted_connection_material"
            key = node.args[0]
        else:
            return "unaccounted_connection_material"
        path = config_projection_path(node, self.aliases)
        if (
            path.root != "node_config"
            or len(path.keys) != 2
            or path.keys[0] != "connection_config"
            or path.keys[1] not in PUBLIC_CONNECTION_FIELDS
            or not isinstance(key, ast.Constant)
            or key.value != path.keys[1]
        ):
            return "unaccounted_connection_material"
        return self.config_container_error(path.node)

    def config_access_error(self, node: ast.AST) -> str:
        kind = config_access_kind(node, self.aliases)
        if kind.startswith("nested"):
            return self.nested_connection_error(node)
        if not kind:
            return "unaccounted_config_value"
        path = config_projection_path(node, self.aliases)
        if path.root == "node_config" and len(path.keys) > 1:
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
        if config_container_kind(
            container, self.aliases
        ) == "service_config" and config_access_kind(container, self.aliases):
            return "unaccounted_connection_material"
        if not safe_config_key(key):
            return "unaccounted_timeout_config"
        reason = self.config_container_error(container)
        if reason:
            return reason
        if isinstance(key, ast.Constant) and key.value == "connection_config":
            return "unaccounted_connection_material"
        assert isinstance(key, ast.Constant)
        if config_container_kind(container, self.aliases) == "service_config":
            if key.value not in PUBLIC_CONNECTION_FIELDS:
                return "unaccounted_connection_material"
            return ""
        if _sensitive_key(key) and key.value not in PUBLIC_CONNECTION_FIELDS:
            return "unaccounted_connection_material"
        return ""
