"""Conservative static support matrix for exact memoized code nodes."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import Any

from server.app.services.node_memo_fingerprint import (
    declared_input_names,
    declared_names_in_order,
)
from server.app.services.node_memo_support_ast import (
    dotted,
    is_ctx,
    is_runtime,
    literal_name,
    runtime_key,
)
from server.app.services.node_memo_support_http import SupportHttp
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
        "platform",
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
        "getpid",
        "getppid",
        "getcwd",
        "gethostname",
        "getlogin",
        "getloadavg",
        "hash",
    }
)
_CONTEXT_ALLOW = frozenset({"config", "artifacts", "checkpoint", "logger"})
_RUNTIME_ALLOW = frozenset(
    {"inputs", "expected_outputs", "node_config", "capability", "cancellation"}
)


class _SupportScan(SupportHttp):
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
                self.bind(item.targets[0].id, item.value)
        return ""

    def bind(self, name: str, value: ast.AST) -> None:
        if isinstance(value, ast.Name) and value.id in {"runtime", "ctx"}:
            self.aliases[name] = value.id
            return
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            normalized = safe_relative(value.value)
            if normalized is not None:
                self.values[name] = normalized
            if value.value.startswith(("https://", "http://")):
                self.endpoints.add(name)
            return
        literal = literal_name(value, self.values, self.aliases, self.inputs, self.outputs)
        if literal is not None:
            self.values[name] = literal
        if self.endpoint(value):
            self.endpoints.add(name)
        if self.payload(value) is True:
            self.payloads.add(name)
        if isinstance(value, ast.Attribute):
            self.aliases[name] = dotted(value, self.aliases)
            return
        if isinstance(value, ast.Call):
            if (
                isinstance(value.func, ast.Name)
                and value.func.id == "getattr"
                and len(value.args) >= 2
            ):
                owner, attribute = value.args[:2]
                if isinstance(attribute, ast.Constant) and isinstance(attribute.value, str):
                    self.aliases[name] = f"{dotted(owner, self.aliases)}.{attribute.value}"
                else:
                    self.dynamic.add(name)
                return
            constructor = dotted(value.func, self.aliases)
            if constructor in {"requests.Session", "httpx.Client"}:
                self.aliases[name] = constructor.rpartition(".")[0]

    def calls(self, tree: ast.AST) -> str:
        for item in ast.walk(tree):
            if (
                isinstance(item, ast.Name)
                and item.id in {"job", "job_dir"}
                and isinstance(item.ctx, ast.Load)
            ):
                return "unaccounted_job_context"
            if isinstance(item, ast.Attribute):
                if is_ctx(item.value, self.aliases) and item.attr not in _CONTEXT_ALLOW | {
                    "service_config"
                }:
                    return f"unaccounted_{item.attr}"
                if item.attr in _BANNED_CALLS:
                    return f"nondeterministic_{item.attr}"
            if isinstance(item, ast.Subscript):
                key = runtime_key(item, self.aliases)
                if key is not None and key not in _RUNTIME_ALLOW:
                    return "unaccounted_runtime_context"
            if not isinstance(item, ast.Call):
                continue
            if isinstance(item.func, ast.Call):
                return "dynamic_context"
            method = dotted(item.func, self.aliases)
            if not method:
                continue
            if method in self.dynamic:
                return "dynamic_context"
            if method == "ctx.service_config":
                service_error = self.service_config(item)
                if service_error:
                    return service_error
            artifact_error = self.artifact(item)
            if artifact_error:
                return artifact_error
            file_error = self.file_io(item, method)
            if file_error:
                return file_error
            http_error = self.http(item, method)
            if http_error:
                return http_error
            if method.rpartition(".")[2] in _BANNED_CALLS:
                return f"nondeterministic_{method.rpartition('.')[2]}"
            if method in {"getattr", "builtins.getattr"} and len(item.args) >= 2:
                owner, attribute = item.args[:2]
                if is_runtime(owner, self.aliases):
                    if (
                        not isinstance(attribute, ast.Constant)
                        or attribute.value not in _RUNTIME_ALLOW
                    ):
                        return "unaccounted_runtime_context"
                elif is_ctx(owner, self.aliases) and (
                    not isinstance(attribute, ast.Constant)
                    or attribute.value not in _CONTEXT_ALLOW | {"service_config"}
                ):
                    return "unaccounted_context"
            if method.rpartition(".")[2] == "get" and isinstance(item.func, ast.Attribute):
                receiver = item.func.value
                if is_runtime(receiver, self.aliases) and (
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
    connection_key: str = "",
    connection_identity_complete: bool = False,
) -> str:
    try:
        inputs = declared_names_in_order(declared_inputs)
        outputs = declared_names_in_order(expected_outputs)
        tree = ast.parse(code_text)
    except (SyntaxError, ValueError):
        return "code_unparseable"
    scanner = _SupportScan(
        inputs, outputs, external_compute, connection_key, connection_identity_complete
    )
    reason = scanner.imports_and_bindings(tree)
    return reason or scanner.calls(tree)


def memo_support(
    node: Any,
    code_text: str,
    *,
    quality_replay: bool = False,
    connection_key: str = "",
    connection_identity_complete: bool = False,
) -> MemoSupport:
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
        connection_key=connection_key,
        connection_identity_complete=connection_identity_complete,
    )
    return MemoSupport(False, reason) if reason else MemoSupport(True)
