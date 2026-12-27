"""Signature-level deterministic JSON call proof."""

from __future__ import annotations

import ast

from server.app.services.node_memo_support_http import SupportHttp

_DUMP_OPTIONS = frozenset(
    {
        "skipkeys",
        "ensure_ascii",
        "check_circular",
        "allow_nan",
        "indent",
        "separators",
        "sort_keys",
        "default",
    }
)


def _dump_signature(item: ast.Call, *, encoder: bool) -> str:
    expected = 0 if encoder else 1
    if len(item.args) != expected or any(keyword.arg is None for keyword in item.keywords):
        return "unsupported_json_operation"
    for keyword in item.keywords:
        if keyword.arg not in _DUMP_OPTIONS:
            return "unsupported_json_hook"
        if keyword.arg == "default" and (
            not isinstance(keyword.value, ast.Constant) or keyword.value.value is not None
        ):
            return "unsupported_json_hook"
    return ""


def json_call_kind(item: ast.Call, method: str) -> tuple[str, str]:
    if method.partition(".")[0] != "json":
        return "", ""
    if method == "json.dumps":
        return "value", _dump_signature(item, encoder=False)
    if method == "json.JSONEncoder":
        return "encoder", _dump_signature(item, encoder=True)
    if method == "json.loads":
        if len(item.args) != 1 or item.keywords:
            return "reject", "unsupported_json_hook"
        return "value", ""
    if method in {"json.JSONDecoder", "json.dump", "json.load"}:
        return "reject", "unsupported_json_hook"
    return "reject", "unsupported_json_operation"


class SupportJson(SupportHttp):
    def __init__(
        self,
        inputs: tuple[str, ...],
        outputs: tuple[str, ...],
        external: bool,
        connection_key: str,
        connection_identity_complete: bool,
    ) -> None:
        super().__init__(inputs, outputs, external, connection_key, connection_identity_complete)
        self.json_encoders: set[str] = set()
        self.encoder_calls: set[ast.AST] = set()

    def arguments(self, item: ast.Call) -> str:
        raise NotImplementedError

    def bind_json(self, name: str, value: ast.AST) -> None:
        self.json_encoders.discard(name)
        if value in self.encoder_calls:
            self.json_encoders.add(name)

    def opaque_value(self, name: str) -> bool:
        return name in self.responses | self.json_encoders

    def json_call(self, item: ast.Call, method: str) -> str | None:
        operation = method.rpartition(".")[2]
        if (
            operation in {"encode", "iterencode"}
            and isinstance(item.func, ast.Attribute)
            and isinstance(item.func.value, ast.Name)
            and item.func.value.id in self.json_encoders
        ):
            if len(item.args) != 1 or item.keywords:
                return "unsupported_json_operation"
            return self.arguments(item)
        kind, reason = json_call_kind(item, method)
        if not kind:
            return None
        if reason:
            return reason
        if kind == "encoder":
            self.encoder_calls.add(item)
        return self.arguments(item)
