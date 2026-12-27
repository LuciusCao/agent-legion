"""Function-scoped, single-assignment proof scanner for memoized code."""

from __future__ import annotations

import ast
from collections.abc import Iterable

from server.app.services.node_memo_support_ast import (
    dotted,
    is_ctx,
    is_runtime,
    literal_name,
    runtime_key,
)
from server.app.services.node_memo_support_callbacks import callback_call_reason
from server.app.services.node_memo_support_config import RUNTIME_ALLOW, config_access_kind
from server.app.services.node_memo_support_json import SupportJson
from server.app.services.node_memo_support_names import (
    decorator_reason,
    function_shadowed_names,
    module_shadowed_names,
)
from server.app.workflows.validation_view import safe_relative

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
_ALLOWED_IMPORTS = frozenset(
    {
        "__future__",
        "json",
        "math",
        "re",
        "requests",
        "httpx",
        "urllib",
        "os",
        "pathlib",
        "workspace_libs",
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
_CONTEXT_ALLOW = frozenset({"config", "artifacts", "checkpoint"})
_ARTIFACT_METHODS = frozenset(
    {
        "path",
        "read_text",
        "read_json",
        "read_json_object",
        "read_bytes",
        "write_text",
        "write_json",
        "write_bytes",
    }
)
_PURE_MODULES = frozenset({"json", "math", "re"})
_SAFE_NAMES = frozenset({"Any", "NodeContext", "Self", "object", "str"})
_PURE_BUILTINS = frozenset(
    {
        "abs",
        "all",
        "any",
        "bool",
        "dict",
        "enumerate",
        "float",
        "int",
        "isinstance",
        "len",
        "list",
        "max",
        "min",
        "range",
        "round",
        "sorted",
        "sum",
        "tuple",
        "zip",
        "Exception",
        "TypeError",
        "ValueError",
    }
)
_PURE_METHODS = frozenset(
    {
        "capitalize",
        "casefold",
        "copy",
        "count",
        "decode",
        "encode",
        "endswith",
        "find",
        "get",
        "index",
        "items",
        "join",
        "keys",
        "lower",
        "lstrip",
        "replace",
        "rsplit",
        "rstrip",
        "split",
        "splitlines",
        "startswith",
        "strip",
        "title",
        "upper",
        "values",
    }
)
_BINDING_NODES = (
    ast.Assign,
    ast.AnnAssign,
    ast.AugAssign,
    ast.NamedExpr,
    ast.Import,
    ast.ImportFrom,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.Delete,
    ast.Global,
    ast.Nonlocal,
)


class SupportScan(SupportJson):
    def __init__(
        self,
        inputs: tuple[str, ...],
        outputs: tuple[str, ...],
        external: bool,
        connection_key: str,
        connection_identity_complete: bool,
        *,
        module_aliases: dict[str, str] | None = None,
        owners: dict[str, str] | None = None,
        shadowed: set[str] | None = None,
        scope: str = "<module>",
    ) -> None:
        super().__init__(inputs, outputs, external, connection_key, connection_identity_complete)
        self.aliases.update(module_aliases or {})
        self.bound = set(self.aliases)
        self.owners = {} if owners is None else owners
        self.shadowed = set() if shadowed is None else set(shadowed)
        self.scope = scope
        self.response_calls: set[ast.AST] = set()

    def module(self, tree: ast.Module) -> tuple[str, list[ast.FunctionDef]]:
        self.shadowed.update(module_shadowed_names(tree))
        functions: list[ast.FunctionDef] = []
        function_names: set[str] = set()
        for item in tree.body:
            if isinstance(item, ast.Import | ast.ImportFrom):
                reason = self.import_bindings(item)
                if reason:
                    return reason, []
            elif isinstance(item, ast.FunctionDef):
                if item.name in function_names:
                    return "unsupported_rebinding", []
                function_names.add(item.name)
                reason = decorator_reason(item, self.aliases)
                if reason:
                    return reason, []
                functions.append(item)
            elif isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant):
                continue
            else:
                return "unsupported_module_statement", []
        return "", functions

    def import_bindings(self, item: ast.Import | ast.ImportFrom) -> str:
        if isinstance(item, ast.Import):
            names = ((alias.name, alias.name, alias.asname) for alias in item.names)
        else:
            root = (item.module or "").partition(".")[0]
            if root in _BANNED_IMPORTS:
                return "nondeterministic_import"
            names = (
                (f"{item.module}.{alias.name}", alias.name, alias.asname) for alias in item.names
            )
        for full_name, short_name, asname in names:
            root = full_name.partition(".")[0]
            if root in _BANNED_IMPORTS:
                return "nondeterministic_import"
            if root not in _ALLOWED_IMPORTS:
                return "unsupported_import"
            local = asname or (
                short_name.partition(".")[0] if isinstance(item, ast.Import) else short_name
            )
            if local in self.bound:
                return "unsupported_rebinding"
            self.bound.add(local)
            self.aliases[local] = (
                full_name
                if asname or not isinstance(item, ast.Import)
                else full_name.partition(".")[0]
            )
        return ""

    def function(self, item: ast.FunctionDef) -> str:
        self.shadowed.update(function_shadowed_names(item))
        arguments = item.args
        if (
            arguments.vararg
            or arguments.kwarg
            or arguments.defaults
            or arguments.kw_defaults
            or arguments.kwonlyargs
            or arguments.posonlyargs
        ):
            return "unsupported_signature"
        if item.name == "run" and (not arguments.args or arguments.args[0].arg != "ctx"):
            return "unsupported_signature"
        for argument in arguments.args:
            if argument.arg in self.bound:
                return "unsupported_rebinding"
            if argument.arg != "ctx":
                owner = self.owners.get(argument.arg)
                if owner is not None and owner != self.scope:
                    return "unsupported_cross_scope_binding"
                self.owners[argument.arg] = self.scope
            self.bound.add(argument.arg)
            if argument.annotation:
                reason = self.expression(argument.annotation)
                if reason:
                    return reason
        if item.returns:
            reason = self.expression(item.returns)
            if reason:
                return reason
        return self.statements(item.body)

    def statements(self, body: list[ast.stmt]) -> str:
        for item in body:
            if isinstance(item, ast.Assign):
                if len(item.targets) != 1 or not isinstance(item.targets[0], ast.Name):
                    return "unsupported_binding"
                reason = self.bind(item.targets[0].id, item.value)
            elif isinstance(item, ast.AnnAssign):
                if not isinstance(item.target, ast.Name) or item.value is None:
                    return "unsupported_binding"
                reason = self.annotation(item.annotation) or self.bind(item.target.id, item.value)
            elif isinstance(
                item, ast.NamedExpr | ast.AugAssign | ast.Delete | ast.Global | ast.Nonlocal
            ):
                return "unsupported_binding"
            elif isinstance(item, ast.Import | ast.ImportFrom):
                reason = self.import_bindings(item)
            elif isinstance(item, ast.Return):
                reason = self.expression(item.value) if item.value else ""
            elif isinstance(item, ast.Expr):
                reason = self.expression(item.value)
            elif isinstance(item, ast.Assert):
                reason = self.expression(item.test)
                if not reason and item.msg:
                    reason = self.expression(item.msg)
            elif isinstance(item, ast.Raise):
                reason = self.expression(item.exc) if item.exc else "unsupported_statement"
            elif isinstance(item, ast.If):
                reason = self.conditional(item)
            elif isinstance(item, ast.Pass):
                reason = ""
            else:
                return "unsupported_statement"
            if reason:
                return reason
        return ""

    def conditional(self, item: ast.If) -> str:
        if any(
            isinstance(node, _BINDING_NODES)
            for part in (item.body, item.orelse)
            for statement in part
            for node in ast.walk(statement)
        ):
            return "unsupported_control_flow"
        reason = self.expression(item.test)
        if reason:
            return reason
        return self.statements(item.body) or self.statements(item.orelse)

    def annotation(self, item: ast.AST) -> str:
        return self.expression(item)

    def claim(self, name: str) -> str:
        if name in self.bound:
            return "unsupported_rebinding"
        owner = self.owners.get(name)
        if owner is not None and owner != self.scope:
            return "unsupported_cross_scope_binding"
        self.owners[name] = self.scope
        self.bound.add(name)
        return ""

    def bind(self, name: str, value: ast.AST) -> str:
        reason = self.claim(name)
        if reason:
            return reason
        if isinstance(value, ast.Name):
            resolved = self.aliases.get(value.id, value.id)
            if resolved in {"runtime", "ctx"}:
                self.aliases[name] = resolved
                return ""
        if isinstance(value, ast.Call) and dotted(value.func, self.aliases) in {
            "getattr",
            "builtins.getattr",
        }:
            alias, reason = self.getattr_alias(value)
            if reason:
                return reason
            self.aliases[name] = alias
            return ""
        reason = self.expression(value)
        if reason:
            return reason
        self.values.pop(name, None)
        self.payloads.discard(name)
        self.payload_reasons.pop(name, None)
        self.endpoints.discard(name)
        self.responses.discard(name)
        self.bind_json(name, value)
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            normalized = safe_relative(value.value)
            if normalized is not None:
                self.values[name] = normalized
        literal = literal_name(value, self.values, self.aliases, self.inputs, self.outputs)
        if literal is not None:
            self.values[name] = literal
        if self.endpoint(value):
            self.endpoints.add(name)
        payload = self.payload(value)
        if payload is True:
            self.payloads.add(name)
        elif isinstance(payload, str):
            self.payload_reasons[name] = payload
        if isinstance(value, ast.Attribute):
            self.aliases[name] = dotted(value, self.aliases)
        if value in self.response_calls:
            self.responses.add(name)
        if isinstance(value, ast.Call) and dotted(value.func, self.aliases) in {
            "requests.Session",
            "httpx.Client",
        }:
            self.aliases[name] = dotted(value.func, self.aliases).rpartition(".")[0]
        return ""

    def getattr_alias(self, item: ast.Call) -> tuple[str, str]:
        if len(item.args) != 2 or item.keywords:
            return "", "dynamic_context"
        owner, attribute = item.args
        if not isinstance(attribute, ast.Constant) or not isinstance(attribute.value, str):
            return "", "dynamic_context"
        name = attribute.value
        if is_runtime(owner, self.aliases):
            if name not in RUNTIME_ALLOW:
                return "", "unaccounted_runtime_context"
        elif is_ctx(owner, self.aliases):
            if name not in _CONTEXT_ALLOW | {"service_config"}:
                return "", f"unaccounted_{name}"
        elif dotted(owner, self.aliases) == "ctx.artifacts":
            if name not in _ARTIFACT_METHODS:
                return "", "unsupported_artifact_operation"
        else:
            return "", "dynamic_context"
        if (
            not is_runtime(owner, self.aliases)
            and not is_ctx(owner, self.aliases)
            and dotted(owner, self.aliases) != "ctx.artifacts"
        ):
            reason = self.expression(owner)
            if reason:
                return "", reason
        return f"{dotted(owner, self.aliases)}.{name}", ""

    def expression(self, item: ast.AST) -> str:
        if isinstance(item, ast.Constant):
            return ""
        if isinstance(item, ast.Name):
            if item.id in {"job", "job_dir"} and isinstance(item.ctx, ast.Load):
                return "unaccounted_job_context"
            resolved = self.aliases.get(item.id, item.id)
            if resolved == "runtime":
                return "unaccounted_runtime_context"
            if resolved == "ctx" or self.opaque_value(item.id):
                return "unaccounted_context_value"
            if item.id in self.aliases:
                return "unsupported_alias_value"
            if item.id in self.bound or item.id in _PURE_BUILTINS | _SAFE_NAMES:
                return ""
            return "unsupported_name"
        if isinstance(item, ast.Attribute):
            return self.attribute(item)
        if isinstance(item, ast.Call):
            return self.call(item)
        if isinstance(
            item,
            ast.NamedExpr
            | ast.Lambda
            | ast.ListComp
            | ast.SetComp
            | ast.DictComp
            | ast.GeneratorExp,
        ):
            return (
                "unsupported_scope"
                if not isinstance(item, ast.NamedExpr)
                else "unsupported_binding"
            )
        if isinstance(item, ast.Subscript):
            if config_access_kind(item, self.aliases):
                return self.config_access_error(item) or self.expression(item.slice)
            key = runtime_key(item, self.aliases)
            if key is not None and key not in RUNTIME_ALLOW:
                return "unaccounted_runtime_context"
            if is_runtime(item.value, self.aliases):
                if key is None:
                    return "unaccounted_runtime_context"
                if key == "node_config":
                    return "unaccounted_config_value"
                return self.expression(item.slice)
            return self.expression(item.value) or self.expression(item.slice)
        if isinstance(item, ast.Slice):
            values = (item.lower, item.upper, item.step)
            return next(
                (reason for value in values if value and (reason := self.expression(value))), ""
            )
        if isinstance(item, ast.Dict):
            if any(key is None for key in item.keys):
                return "unsupported_expression"
            return self.expressions(
                [key for key in item.keys if key is not None]
            ) or self.expressions(item.values)
        if isinstance(item, ast.List | ast.Tuple):
            return self.expressions(item.elts)
        if isinstance(item, ast.BinOp):
            if isinstance(item.op, ast.Mod):
                return "unsupported_expression"
            return self.expressions([item.left, item.right])
        if isinstance(item, ast.UnaryOp):
            return self.expression(item.operand)
        if isinstance(item, ast.BoolOp):
            return self.expressions(item.values)
        if isinstance(item, ast.Compare):
            return self.expressions([item.left, *item.comparators])
        if isinstance(item, ast.IfExp):
            return self.expressions([item.test, item.body, item.orelse])
        return "unsupported_expression"

    def expressions(self, items: Iterable[ast.AST]) -> str:
        for item in items:
            reason = self.expression(item)
            if reason:
                return reason
        return ""

    def attribute(self, item: ast.Attribute) -> str:
        if isinstance(item.value, ast.NamedExpr):
            return "unsupported_binding"
        if is_ctx(item.value, self.aliases):
            if item.attr not in _CONTEXT_ALLOW | {"service_config"}:
                return f"unaccounted_{item.attr}"
            return (
                "unaccounted_config_value" if item.attr == "config" else "unaccounted_context_value"
            )
        if isinstance(item.value, ast.Name) and item.value.id in self.responses:
            return (
                "" if item.attr in {"content", "status_code", "text"} else "unsupported_attribute"
            )
        method = dotted(item, self.aliases)
        if method.partition(".")[0] in _PURE_MODULES:
            return ""
        return "unsupported_attribute"

    def call(self, item: ast.Call) -> str:
        if isinstance(item.func, ast.Call):
            return "dynamic_context"
        method = dotted(item.func, self.aliases)
        if not method:
            return "unsupported_call"
        if (
            isinstance(item.func, ast.Attribute)
            and is_ctx(item.func.value, self.aliases)
            and item.func.attr not in _CONTEXT_ALLOW | {"service_config"}
        ):
            return f"unaccounted_{item.func.attr}"
        operation = method.rpartition(".")[2]
        if operation in _BANNED_CALLS:
            return f"nondeterministic_{operation}"
        if method in {"getattr", "builtins.getattr"}:
            _, reason = self.getattr_alias(item)
            return reason or self.arguments(item)
        if method == "ctx.service_config":
            reason = self.service_config(item)
            if reason:
                return reason
            return "unaccounted_config_value"
        if config_access_kind(item, self.aliases):
            return self.config_access_error(item) or self.arguments(item)
        if method == "runtime.get" or (
            operation == "get"
            and isinstance(item.func, ast.Attribute)
            and is_runtime(item.func.value, self.aliases)
        ):
            return self.runtime_get(item)
        if isinstance(item.func, ast.Attribute) and is_runtime(item.func.value, self.aliases):
            return "unaccounted_runtime_context"
        if method.startswith("ctx.artifacts."):
            return self.artifact_call(item)
        access = self.declared_file_access(item, method)
        if access is not None:
            return self.file_call(item, method)
        reason = self.file_io(item, method)
        if reason:
            return reason
        if method == "ctx.checkpoint":
            return "" if not item.args and not item.keywords else "unsupported_call"
        root = method.partition(".")[0]
        if method in {"requests.Session", "httpx.Client"}:
            return "" if not item.args and not item.keywords else "unsupported_call"
        if root in {"requests", "httpx", "urllib", "workspace_libs"}:
            reason = self.http(item, method)
            if reason:
                return reason
            if root in {"requests", "httpx"} and operation in {"get", "post"}:
                self.response_calls.add(item)
            return self.arguments(item)
        if operation == "json" and isinstance(item.func, ast.Attribute):
            if isinstance(item.func.value, ast.Name) and item.func.value.id in self.responses:
                return "" if not item.args and not item.keywords else "unsupported_call"
            return "unsupported_call"
        json_reason = self.json_call(item, method)
        if json_reason is not None:
            return json_reason
        callback_reason = callback_call_reason(item, method, self.aliases, self.shadowed)
        if callback_reason is not None:
            return callback_reason or self.arguments(item)
        if root in _PURE_MODULES or method in _PURE_BUILTINS:
            return self.arguments(item)
        if isinstance(item.func, ast.Attribute) and operation in _PURE_METHODS:
            return self.expression(item.func.value) or self.arguments(item)
        return "unsupported_call"

    def artifact_call(self, item: ast.Call) -> str:
        reason = self.artifact(item)
        if reason:
            return reason
        operation = dotted(item.func, self.aliases).rpartition(".")[2]
        expected = 2 if operation.startswith("write_") else 1
        if len(item.args) != expected or item.keywords:
            return "unsupported_artifact_operation"
        return self.arguments(item)

    def file_call(self, item: ast.Call, method: str) -> str:
        reason = self.file_io(item, method)
        if reason:
            return reason
        operation = method.rpartition(".")[2]
        expected = 1 if operation.startswith("write_") else 0
        if len(item.args) != expected or item.keywords:
            return "unsupported_file_operation"
        return self.arguments(item)

    def arguments(self, item: ast.Call) -> str:
        if any(keyword.arg is None for keyword in item.keywords):
            return "unsupported_call"
        return self.expressions([*item.args, *(keyword.value for keyword in item.keywords)])
