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
    return (isinstance(node, ast.Name) and aliases.get(node.id, node.id) == "runtime") or (
        isinstance(node, ast.Attribute) and node.attr == "_runtime"
    )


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


def artifact_path(
    node: ast.AST,
    values: dict[str, str],
    aliases: dict[str, str],
    inputs: tuple[str, ...],
    outputs: tuple[str, ...],
) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    if dotted(node.func, aliases) != "ctx.artifacts.path" or not node.args:
        return None
    name = literal_name(node.args[0], values, aliases, inputs, outputs)
    if name in inputs:
        return "read"
    if name in outputs:
        return "write"
    return None


def unwrap_path(node: ast.AST) -> ast.AST:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Path":
        return node.args[0] if node.args else node
    if isinstance(node, ast.Call) and dotted(node.func, {}) == "pathlib.Path":
        return node.args[0] if node.args else node
    return node
