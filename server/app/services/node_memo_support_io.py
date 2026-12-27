"""Declared artifact and file-IO support checks for memoized code."""

from __future__ import annotations

import ast

from server.app.services.node_memo_support_ast import (
    artifact_path,
    dotted,
    literal_name,
    unwrap_path,
)

_READ_METHODS = frozenset({"read_text", "read_json", "read_json_object", "read_bytes"})
_WRITE_METHODS = frozenset({"write_text", "write_json", "write_bytes"})
_FILE_METHODS = (
    _READ_METHODS
    | _WRITE_METHODS
    | frozenset(
        {
            "open",
            "unlink",
            "remove",
            "rmdir",
            "makedirs",
            "rename",
            "replace",
            "mkdir",
            "chdir",
            "chmod",
            "utime",
            "copyfile",
            "copy",
            "move",
            "rmtree",
            "read",
            "write",
            "sendfile",
            "truncate",
            "fsync",
            "close",
        }
    )
)
_MUTATING_FILE_METHODS = frozenset(
    {
        "write_text",
        "write_json",
        "write_bytes",
        "write",
        "unlink",
        "remove",
        "rmdir",
        "makedirs",
        "rename",
        "replace",
        "mkdir",
        "chdir",
        "chmod",
        "utime",
        "copyfile",
        "copy",
        "move",
        "rmtree",
        "sendfile",
        "truncate",
        "fsync",
        "close",
    }
)


class SupportIO:
    def __init__(
        self,
        inputs: tuple[str, ...],
        outputs: tuple[str, ...],
        external: bool,
        connection_key: str,
        connection_identity_complete: bool,
    ) -> None:
        self.inputs = inputs
        self.outputs = outputs
        self.external = external
        self.connection_key = connection_key
        self.connection_identity_complete = connection_identity_complete
        self.aliases: dict[str, str] = {}
        self.values: dict[str, str] = {}
        self.payloads: set[str] = set()
        self.payload_reasons: dict[str, str] = {}
        self.endpoints: set[str] = set()
        self.responses: set[str] = set()
        self.connection_values: set[str] = set()
        self.dynamic: set[str] = set()
        self.service_error = ""

    def artifact(self, item: ast.Call) -> str:
        method = dotted(item.func, self.aliases)
        if not method.startswith("ctx.artifacts."):
            return ""
        operation = method.rpartition(".")[2]
        if operation == "path":
            return (
                ""
                if artifact_path(item, self.values, self.aliases, self.inputs, self.outputs)
                else "unproven_artifact_name"
            )
        if operation not in _READ_METHODS | _WRITE_METHODS or not item.args:
            return "unsupported_artifact_operation"
        name = literal_name(item.args[0], self.values, self.aliases, self.inputs, self.outputs)
        if operation in _READ_METHODS and name not in self.inputs:
            return "undeclared_artifact_read"
        if operation in _WRITE_METHODS and name not in self.outputs:
            return "undeclared_artifact_write"
        return ""

    def declared_file_access(self, item: ast.Call, method: str) -> str | None:
        if method.startswith("ctx.artifacts.") or not isinstance(item.func, ast.Attribute):
            return None
        receiver = unwrap_path(item.func.value, self.aliases)
        return artifact_path(receiver, self.values, self.aliases, self.inputs, self.outputs)

    def file_io(self, item: ast.Call, method: str) -> str:
        if method.startswith("ctx.artifacts."):
            return ""
        operation = method.rpartition(".")[2]
        access = self.declared_file_access(item, method)
        if access is not None:
            if operation not in _READ_METHODS | _WRITE_METHODS:
                return "unsupported_file_operation"
            if operation in _READ_METHODS and access != "read":
                return "undeclared_artifact_read"
            if operation in _WRITE_METHODS | _MUTATING_FILE_METHODS and access != "write":
                return "undeclared_artifact_write"
            return ""
        if method in {"open", "Path", "pathlib.Path"} or operation in _FILE_METHODS:
            return "unaccounted_file_io"
        return ""
