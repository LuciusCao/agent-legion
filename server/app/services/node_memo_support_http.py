"""External-compute endpoint, payload and service-config proof checks."""

from __future__ import annotations

import ast
from collections.abc import Iterable
from http import HTTPMethod

from server.app.services.node_memo_support_ast import dotted, is_ctx, runtime_key
from server.app.services.node_memo_support_io import SupportIO

_HTTP_COMPUTE_METHODS = frozenset({"get", "post", "fetch_json", "download"})
_HTTP_MUTATION_METHODS = frozenset({"put", "patch", "request", HTTPMethod.DELETE.value})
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


class SupportHttp(SupportIO):
    def endpoint(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value.startswith(("https://", "http://"))
        if isinstance(node, ast.Name):
            return node.id in self.endpoints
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
                self.service_error = self.service_config(base)
                return not self.service_error
        if isinstance(node, ast.Call) and dotted(node.func, self.aliases) == "ctx.service_config":
            self.service_error = self.service_config(node)
            return not self.service_error
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            return (
                is_ctx(node.func.value, self.aliases)
                and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr == "config"
            )
        return False

    def payload(self, node: ast.AST) -> bool | str:
        if isinstance(node, ast.Name):
            return "unproven_payload" if node.id not in self.payloads else True
        if isinstance(node, ast.Constant):
            return True
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return self.payloads_or_reason(node.elts)
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=False):
                if (
                    isinstance(key, ast.Constant)
                    and key.value not in _BENIGN_PAYLOAD_KEYS
                    and (
                        not isinstance(value, ast.Constant)
                        or value.value not in (False, None, "", 0)
                    )
                ):
                    return "non_idempotent_effect"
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
        if isinstance(node, ast.Call):
            method = dotted(node.func, self.aliases)
            if method.startswith("ctx.artifacts."):
                error = self.artifact(node)
                return error if error else True
            if is_ctx(node.func, self.aliases) and isinstance(node.func, ast.Attribute):
                return node.func.attr in {"config", "service_config"}
        return "unproven_payload"

    def payloads_or_reason(self, nodes: Iterable[ast.AST]) -> bool | str:
        for node in nodes:
            verdict = self.payload(node)
            if verdict is not True:
                return verdict
        return True

    def service_config(self, item: ast.Call) -> str:
        if not self.connection_identity_complete:
            return "unaccounted_service_config"
        if item.args and (
            not isinstance(item.args[0], ast.Constant) or item.args[0].value != self.connection_key
        ):
            return "unaccounted_service_config"
        return ""

    def http(self, item: ast.Call, method: str) -> str:
        root = method.partition(".")[0]
        operation = method.rpartition(".")[2]
        if root not in {"requests", "httpx", "urllib", "workspace_libs"}:
            return ""
        if operation in _HTTP_MUTATION_METHODS:
            return "external_mutation"
        if operation == "urlopen":
            return "unsupported_urlopen"
        if operation not in _HTTP_COMPUTE_METHODS:
            return "unsupported_external_operation"
        if not self.external:
            return "external_side_effect"
        endpoint = item.args[0] if item.args else None
        if endpoint is None or not self.endpoint(endpoint):
            return self.service_error or "unproven_endpoint"
        if operation == "post":
            payloads = [
                keyword.value
                for keyword in item.keywords
                if keyword.arg in {"json", "data", "files"}
            ]
            if not payloads:
                return "unproven_payload"
            verdict = self.payloads_or_reason(payloads)
            if isinstance(verdict, str):
                return verdict
        return ""
