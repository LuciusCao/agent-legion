"""AST naming and declared-artifact helpers for memo support scanning."""

from __future__ import annotations

import ast

from server.app.workflows.validation_view import safe_relative


def dotted(node: ast.AST, aliases: dict[str, str]) -> str:
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        prefix = dotted(node.value, aliases)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


def is_runtime(node: ast.AST, aliases: dict[str, str]) -> bool:
    return isinstance(node, ast.Name) and node.id == "runtime" and node.id not in aliases


def is_ctx(node: ast.AST, aliases: dict[str, str]) -> bool:
    return isinstance(node, ast.Name) and aliases.get(node.id, node.id) == "ctx"


def runtime_key(node: ast.AST, aliases: dict[str, str]) -> str | None:
    if not isinstance(node, ast.Subscript) or not is_runtime(node.value, aliases):
        return None
    return str(node.slice.value) if isinstance(node.slice, ast.Constant) else None


def list_item(
    node: ast.AST, aliases: dict[str, str], inputs: tuple[str, ...], outputs: tuple[str, ...]
) -> str | None:
    if not isinstance(node, ast.Subscript) or not isinstance(node.slice, ast.Constant):
        return None
    if not isinstance(node.slice.value, int):
        return None
    key = runtime_key(node.value, aliases)
    if key == "inputs":
        values = inputs
    elif key == "expected_outputs":
        values = outputs
    else:
        return None
    index = node.slice.value
    return values[index] if 0 <= index < len(values) else None


def literal_name(
    node: ast.AST,
    values: dict[str, str],
    aliases: dict[str, str],
    inputs: tuple[str, ...],
    outputs: tuple[str, ...],
) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return safe_relative(node.value)
    if isinstance(node, ast.Name):
        return values.get(node.id)
    item = list_item(node, aliases, inputs, outputs)
    return safe_relative(item) if item is not None else None


def _single_positional(node: ast.Call) -> bool:
    return len(node.args) == 1 and not node.keywords and not isinstance(node.args[0], ast.Starred)


def artifact_path(
    node: ast.AST,
    values: dict[str, str],
    aliases: dict[str, str],
    inputs: tuple[str, ...],
    outputs: tuple[str, ...],
) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    if dotted(node.func, aliases) != "ctx.artifacts.path" or not _single_positional(node):
        return None
    name = literal_name(node.args[0], values, aliases, inputs, outputs)
    if name in inputs:
        return "read"
    if name in outputs:
        return "write"
    return None


_PATH_CONSTRUCTORS = frozenset({"pathlib.Path", "pathlib.PurePath"})


def unwrap_path(node: ast.AST, aliases: dict[str, str]) -> ast.AST:
    if not isinstance(node, ast.Call):
        return node
    root = node.func
    while isinstance(root, ast.Attribute):
        root = root.value
    if not isinstance(root, ast.Name) or root.id not in aliases:
        return node
    if dotted(node.func, aliases) not in _PATH_CONSTRUCTORS:
        return node
    if not _single_positional(node):
        return node
    return node.args[0]
