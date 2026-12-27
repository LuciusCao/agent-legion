"""External-compute endpoint and idempotent HTTP proof checks."""

from __future__ import annotations

import ast
from http import HTTPMethod

from server.app.services.node_memo_support_ast import dotted, is_ctx, runtime_key
from server.app.services.node_memo_support_payload import SupportPayload

_HTTP_COMPUTE_METHODS = frozenset({"get", "post", "fetch_json"})
_HTTP_MUTATION_METHODS = frozenset({"put", "patch", "request", HTTPMethod.DELETE.value})
_HTTP_PAYLOAD_KEYWORDS = frozenset({"json", "data", "files", "params", "headers"})


class SupportHttp(SupportPayload):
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
        if isinstance(node, ast.Call):
            if dotted(node.func, self.aliases) == "ctx.service_config":
                self.service_error = self.service_config(node)
                return not self.service_error
            return self.config_get(node)
        return False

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
        if root in {"requests", "httpx"}:
            if len(item.args) != 1:
                return "unsupported_external_operation"
            for keyword in item.keywords:
                if keyword.arg is None or keyword.arg not in _HTTP_PAYLOAD_KEYWORDS | {"timeout"}:
                    return "unsupported_external_operation"
                if keyword.arg == "timeout" and (
                    not isinstance(keyword.value, ast.Constant)
                    or not isinstance(keyword.value.value, (int, float))
                    or keyword.value.value <= 0
                ):
                    return "unsupported_external_operation"
        elif not item.args:
            return "unproven_endpoint"
        endpoint = item.args[0]
        if not self.endpoint(endpoint):
            return self.service_error or "unproven_endpoint"
        payload_nodes = [
            keyword.value for keyword in item.keywords if keyword.arg in _HTTP_PAYLOAD_KEYWORDS
        ]
        if root == "workspace_libs":
            payload_nodes.extend(item.args[1:])
        if operation == "post" and not any(
            keyword.arg in {"json", "data", "files"} for keyword in item.keywords
        ):
            return "unproven_payload"
        verdict = self.payloads_or_reason(payload_nodes)
        if isinstance(verdict, str):
            return verdict
        return ""
