"""Literal, non-timeout config projection proof."""

from __future__ import annotations

import ast

from server.app.services.node_memo_support_connection import (
    SupportConnection,
    config_access_kind,
)
from server.app.services.node_memo_support_io import SupportIO

RUNTIME_ALLOW = frozenset({"inputs", "expected_outputs", "node_config", "capability"})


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


class SupportConfig(SupportConnection, SupportRuntimeGet, SupportIO):
    def config_value(self, node: ast.AST) -> bool:
        return bool(config_access_kind(node, self.aliases)) and not self.config_access_error(node)
