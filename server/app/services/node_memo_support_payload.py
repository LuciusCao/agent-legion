"""Keyed payload and exact service-config proof checks."""

from __future__ import annotations

import ast
from collections.abc import Iterable

from server.app.services.node_memo_support_ast import dotted, is_ctx, runtime_key
from server.app.services.node_memo_support_io import SupportIO

_BENIGN_PAYLOAD_KEYS = frozenset(
    {
        "text",
        "prompt",
        "input",
        "inputs",
        "audio",
        "file",
        "files",
        "data",
        "json",
        "params",
        "language",
        "model",
        "subject",
        "content",
        "question",
        "answer",
        "url",
        "path",
        "name",
        "value",
        "values",
        "items",
        "id",
        "type",
        "format",
        "codec",
        "sample_rate",
        "channels",
        "duration",
        "timestamp",
        "result",
        "output",
        "status",
        "enabled",
        "options",
        "config",
    }
)


class SupportPayload(SupportIO):
    def config_get(self, node: ast.Call) -> bool:
        return (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and is_ctx(node.func.value, self.aliases)
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "config"
            and 1 <= len(node.args) <= 2
            and not node.keywords
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        )

    def payload(self, node: ast.AST) -> bool | str:
        if isinstance(node, ast.Name):
            if node.id in self.payloads:
                return True
            return self.payload_reasons.get(node.id, "unproven_payload")
        if isinstance(node, ast.Constant):
            return True
        if isinstance(node, (ast.List, ast.Tuple)):
            return self.payloads_or_reason(node.elts)
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=False):
                if key is None:
                    return "unproven_payload"
                if (
                    isinstance(key, ast.Constant)
                    and key.value not in _BENIGN_PAYLOAD_KEYS
                    and (
                        not isinstance(value, ast.Constant)
                        or value.value not in (False, None, "", 0)
                    )
                ):
                    return "non_idempotent_effect"
                if not isinstance(key, ast.Constant):
                    return "unproven_payload"
            return self.payloads_or_reason(node.values)
        if isinstance(node, ast.Subscript):
            base = node.value
            if (
                is_ctx(base, self.aliases)
                and isinstance(base, ast.Attribute)
                and base.attr == "config"
            ):
                return True
            if runtime_key(base, self.aliases) == "node_config":
                return True
            if (
                isinstance(base, ast.Call)
                and dotted(base.func, self.aliases) == "ctx.service_config"
            ):
                error = self.service_config(base)
                return error if error else True
        if isinstance(node, ast.Call):
            method = dotted(node.func, self.aliases)
            if method.startswith("ctx.artifacts."):
                error = self.artifact(node)
                return error if error else True
            if method == "ctx.service_config":
                error = self.service_config(node)
                return error if error else True
            if self.config_get(node):
                return True
        return "unproven_payload"

    def payloads_or_reason(self, nodes: Iterable[ast.AST]) -> bool | str:
        for node in nodes:
            verdict = self.payload(node)
            if verdict is not True:
                return verdict
        return True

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
