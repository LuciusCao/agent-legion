"""Keyed payload proof checks."""

from __future__ import annotations

import ast
from collections.abc import Iterable

from server.app.services.node_memo_support_ast import dotted
from server.app.services.node_memo_support_config import SupportConfig, config_access_kind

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


class SupportPayload(SupportConfig):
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
        if config_access_kind(node, self.aliases):
            error = self.config_access_error(node)
            return error if error else True
        if isinstance(node, ast.Call):
            method = dotted(node.func, self.aliases)
            if method.startswith("ctx.artifacts."):
                error = self.artifact(node)
                return error if error else True
        return "unproven_payload"

    def payloads_or_reason(self, nodes: Iterable[ast.AST]) -> bool | str:
        for node in nodes:
            verdict = self.payload(node)
            if verdict is not True:
                return verdict
        return True
