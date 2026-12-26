"""Conservative static support matrix for exact memoized code nodes."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from http import HTTPMethod
from typing import Any

from server.app.services.node_memo_fingerprint import (
    declared_input_names,
    declared_names_in_order,
)
from server.app.workflows.validation_view import safe_relative


@dataclass(frozen=True)
class MemoSupport:
    supported: bool
    reason: str = ""


_BANNED_IMPORTS = frozenset(
    {
        "random",
        "time",
        "datetime",
        "uuid",
        "secrets",
        "subprocess",
        "socket",
        "importlib",
        "tempfile",
    }
)
_BANNED_CALLS = frozenset(
    {
        "random",
        "randint",
        "randrange",
        "randbytes",
        "getrandbits",
        "uuid1",
        "uuid3",
        "uuid4",
        "uuid5",
        "now",
        "today",
        "utcnow",
        "time",
        "time_ns",
        "monotonic",
        "monotonic_ns",
        "perf_counter",
        "perf_counter_ns",
        "urandom",
        "getenv",
        "environ",
        "system",
        "popen",
        "fork",
        "eval",
        "exec",
        "compile",
        "__import__",
    }
)
_CONTEXT_ALLOW = frozenset({"config", "artifacts", "checkpoint", "logger", "service_config"})
_RUNTIME_ALLOW = frozenset(
    {"inputs", "expected_outputs", "node_config", "capability", "cancellation"}
)
_READ_METHODS = frozenset({"read_text", "read_json", "read_json_object", "read_bytes"})
_WRITE_METHODS = frozenset({"write_text", "write_json", "write_bytes"})
_FILE_METHODS = (
    _READ_METHODS | _WRITE_METHODS | frozenset({"open", "unlink", "rename", "replace", "mkdir"})
)
_HTTP_COMPUTE_METHODS = frozenset({"get", "post", "fetch_json", "download", "urlopen"})
_HTTP_MUTATION_METHODS = frozenset({"put", "patch", "request", HTTPMethod.DELETE.value})


def _dotted(node: ast.AST, aliases: dict[str, str]) -> str:
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        prefix = _dotted(node.value, aliases)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


def _is_runtime(node: ast.AST) -> bool:
    return (isinstance(node, ast.Name) and node.id == "runtime") or (
        isinstance(node, ast.Attribute) and node.attr == "_runtime"
    )


def _is_ctx(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id == "ctx"


def _runtime_key(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Subscript) or not _is_runtime(node.value):
        return None
    return str(node.slice.value) if isinstance(node.slice, ast.Constant) else None


def _list_item(node: ast.AST, inputs: tuple[str, ...], outputs: tuple[str, ...]) -> str | None:
    if not isinstance(node, ast.Subscript) or not isinstance(node.slice, ast.Constant):
        return None
    if not isinstance(node.slice.value, int):
        return None
    key = _runtime_key(node.value)
    if key == "inputs":
        values = inputs
    elif key == "expected_outputs":
        values = outputs
    else:
        return None
    index = node.slice.value
    return values[index] if 0 <= index < len(values) else None


def _literal_name(
    node: ast.AST,
    values: dict[str, str],
    inputs: tuple[str, ...],
    outputs: tuple[str, ...],
) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return safe_relative(node.value)
    if isinstance(node, ast.Name):
        return values.get(node.id)
    item = _list_item(node, inputs, outputs)
    if item is not None:
        return safe_relative(item)
    return None


def _artifact_path(
    node: ast.AST,
    values: dict[str, str],
    aliases: dict[str, str],
    inputs: tuple[str, ...],
    outputs: tuple[str, ...],
) -> str | None:
    """Return read/write when node is ctx.artifacts.path(<declared literal>)."""
    if not isinstance(node, ast.Call):
        return None
    if _dotted(node.func, aliases) != "ctx.artifacts.path" or not node.args:
        return None
    name = _literal_name(node.args[0], values, inputs, outputs)
    if name in inputs:
        return "read"
    if name in outputs:
        return "write"
    return None


def _unwrap_path(node: ast.AST) -> ast.AST:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Path":
        return node.args[0] if node.args else node
    if isinstance(node, ast.Call) and _dotted(node.func, {}) == "pathlib.Path":
        return node.args[0] if node.args else node
    return node


class _SupportScan:
    def __init__(self, inputs: tuple[str, ...], outputs: tuple[str, ...], external: bool) -> None:
        self.inputs = inputs
        self.outputs = outputs
        self.external = external
        self.aliases: dict[str, str] = {}
        self.values: dict[str, str] = {}

    def imports_and_bindings(self, tree: ast.AST) -> str:
        for item in ast.walk(tree):
            if isinstance(item, ast.Import):
                for alias in item.names:
                    root = alias.name.partition(".")[0]
                    if root in _BANNED_IMPORTS:
                        return "nondeterministic_import"
                    self.aliases[alias.asname or root] = alias.name
            elif isinstance(item, ast.ImportFrom):
                root = (item.module or "").partition(".")[0]
                if root in _BANNED_IMPORTS:
                    return "nondeterministic_import"
                for alias in item.names:
                    self.aliases[alias.asname or alias.name] = f"{item.module}.{alias.name}"
            elif (
                isinstance(item, ast.Assign)
                and len(item.targets) == 1
                and isinstance(item.targets[0], ast.Name)
            ):
                name = item.targets[0].id
                if isinstance(item.value, ast.Constant) and isinstance(item.value.value, str):
                    normalized = safe_relative(item.value.value)
                    if normalized is not None:
                        self.values[name] = normalized
                literal = _literal_name(item.value, self.values, self.inputs, self.outputs)
                if literal is not None:
                    self.values[name] = literal
                if isinstance(item.value, ast.Call):
                    constructor = _dotted(item.value.func, self.aliases)
                    if constructor in {"requests.Session", "httpx.Client"}:
                        self.aliases[name] = constructor.rpartition(".")[0]
        return ""

    def artifact(self, item: ast.Call) -> str:
        method = _dotted(item.func, self.aliases)
        if not method.startswith("ctx.artifacts."):
            return ""
        operation = method.rpartition(".")[2]
        if operation == "path":
            return (
                ""
                if _artifact_path(item, self.values, self.aliases, self.inputs, self.outputs)
                else "unproven_artifact_name"
            )
        if operation not in _READ_METHODS | _WRITE_METHODS or not item.args:
            return "unsupported_artifact_operation"
        name = _literal_name(item.args[0], self.values, self.inputs, self.outputs)
        if operation in _READ_METHODS and name not in self.inputs:
            return "undeclared_artifact_read"
        if operation in _WRITE_METHODS and name not in self.outputs:
            return "undeclared_artifact_write"
        return ""

    def file_io(self, item: ast.Call, method: str) -> str:
        if method.startswith("ctx.artifacts."):
            return ""
        operation = method.rpartition(".")[2]
        if operation not in _FILE_METHODS:
            return ""
        receiver = _unwrap_path(item.func.value) if isinstance(item.func, ast.Attribute) else None
        access = (
            _artifact_path(receiver, self.values, self.aliases, self.inputs, self.outputs)
            if receiver
            else None
        )
        if access is not None:
            if (
                operation in _WRITE_METHODS | {"unlink", "rename", "replace", "mkdir"}
                and access != "write"
            ):
                return "undeclared_artifact_write"
            return ""
        return "unaccounted_file_io"

    def http(self, method: str) -> str:
        root = method.partition(".")[0]
        operation = method.rpartition(".")[2]
        if root not in {"requests", "httpx", "urllib", "workspace_libs"}:
            return ""
        if operation in _HTTP_MUTATION_METHODS:
            return "external_mutation"
        if operation in _HTTP_COMPUTE_METHODS:
            return "" if self.external else "external_side_effect"
        return "unsupported_external_operation"

    def calls(self, tree: ast.AST) -> str:
        for item in ast.walk(tree):
            if (
                isinstance(item, ast.Name)
                and item.id in {"job", "job_dir"}
                and isinstance(item.ctx, ast.Load)
            ):
                return "unaccounted_job_context"
            if isinstance(item, ast.Attribute):
                if _is_ctx(item.value) and item.attr not in _CONTEXT_ALLOW:
                    return f"unaccounted_{item.attr}"
                if item.attr in _BANNED_CALLS:
                    return f"nondeterministic_{item.attr}"
            if isinstance(item, ast.Subscript):
                key = _runtime_key(item)
                if key is not None and key not in _RUNTIME_ALLOW:
                    return "unaccounted_runtime_context"
            if not isinstance(item, ast.Call):
                continue
            method = _dotted(item.func, self.aliases)
            if not method:
                continue
            artifact_error = self.artifact(item)
            if artifact_error:
                return artifact_error
            file_error = self.file_io(item, method)
            if file_error:
                return file_error
            http_error = self.http(method)
            if http_error:
                return http_error
            if method.rpartition(".")[2] in _BANNED_CALLS:
                return f"nondeterministic_{method.rpartition('.')[2]}"
            if method in {"getattr", "builtins.getattr"} and len(item.args) >= 2:
                owner, attribute = item.args[:2]
                if _is_runtime(owner):
                    if (
                        not isinstance(attribute, ast.Constant)
                        or attribute.value not in _RUNTIME_ALLOW
                    ):
                        return "unaccounted_runtime_context"
                elif _is_ctx(owner) and (
                    not isinstance(attribute, ast.Constant) or attribute.value not in _CONTEXT_ALLOW
                ):
                    return "unaccounted_context"
            if method.rpartition(".")[2] == "get" and isinstance(item.func, ast.Attribute):
                receiver = item.func.value
                if _is_runtime(receiver) and (
                    not item.args
                    or not isinstance(item.args[0], ast.Constant)
                    or item.args[0].value not in _RUNTIME_ALLOW
                ):
                    return "unaccounted_runtime_context"
        return ""


def code_side_effect_reason(
    code_text: str,
    *,
    declared_inputs: tuple[str, ...] = (),
    expected_outputs: tuple[str, ...] = (),
    external_compute: bool = False,
) -> str:
    try:
        inputs = declared_names_in_order(declared_inputs)
        outputs = declared_names_in_order(expected_outputs)
        tree = ast.parse(code_text)
    except (SyntaxError, ValueError):
        return "code_unparseable"
    scanner = _SupportScan(inputs, outputs, external_compute)
    reason = scanner.imports_and_bindings(tree)
    return reason or scanner.calls(tree)


def memo_support(node: Any, code_text: str, *, quality_replay: bool = False) -> MemoSupport:
    if not getattr(node, "memoize", False):
        return MemoSupport(False, "not_opted_in")
    if quality_replay:
        return MemoSupport(False, "quality_replay")
    if getattr(node, "node_type", "") != "code":
        return MemoSupport(False, "not_code")
    if getattr(node, "shard", None) is not None or getattr(node, "reduce", None) is not None:
        return MemoSupport(False, "sharded")
    if getattr(node, "material", False):
        return MemoSupport(False, "material")
    if getattr(node, "shared_resources", ()):
        return MemoSupport(False, "shared_resources")
    outputs = tuple(getattr(node, "outputs", ()) or ())
    if not outputs:
        return MemoSupport(False, "zero_outputs")
    try:
        inputs = set(declared_input_names(getattr(node, "inputs", ()) or ()))
        normalized_outputs = declared_input_names(outputs)
    except ValueError:
        return MemoSupport(False, "unsafe_artifact_name")
    if len(normalized_outputs) != len(outputs):
        return MemoSupport(False, "duplicate_output")
    if inputs.intersection(normalized_outputs):
        return MemoSupport(False, "read_modify_write")
    reason = code_side_effect_reason(
        code_text,
        declared_inputs=tuple(getattr(node, "inputs", ()) or ()),
        expected_outputs=outputs,
        external_compute=bool(getattr(node, "memoize_external_compute", False)),
    )
    return MemoSupport(False, reason) if reason else MemoSupport(True)
