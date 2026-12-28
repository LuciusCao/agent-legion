"""Lexical name binding and decorator proof helpers."""

from __future__ import annotations

import ast

from server.app.services.node_memo_support_ast import dotted


def _module_bindings(item: ast.stmt) -> set[str]:
    if isinstance(item, ast.Import):
        return {alias.asname or alias.name.partition(".")[0] for alias in item.names}
    if isinstance(item, ast.ImportFrom):
        return {alias.asname or alias.name for alias in item.names}
    if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return {item.name}
    return {
        node.id
        for node in ast.walk(item)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
    }


def module_shadowed_names(tree: ast.Module) -> set[str]:
    return {name for item in tree.body for name in _module_bindings(item)}


def module_rebound_imports(tree: ast.Module) -> set[str]:
    imported: set[str] = set()
    bound: set[str] = set()
    rebound: set[str] = set()
    for item in tree.body:
        names = _module_bindings(item)
        if isinstance(item, ast.Import | ast.ImportFrom):
            rebound.update(names & (imported | bound))
            imported.update(names)
        else:
            rebound.update(names & imported)
            bound.update(names)
    return rebound


def function_shadowed_names(item: ast.FunctionDef) -> set[str]:
    names = {
        argument.arg
        for argument in (
            *item.args.posonlyargs,
            *item.args.args,
            *item.args.kwonlyargs,
            item.args.vararg,
            item.args.kwarg,
        )
        if argument is not None
    }
    for node in ast.walk(item):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, ast.Import):
            names.update(alias.asname or alias.name.partition(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.update(alias.asname or alias.name for alias in node.names)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) or (
            isinstance(node, ast.ExceptHandler) and node.name
        ):
            names.add(str(node.name))
        elif isinstance(node, ast.Global | ast.Nonlocal):
            names.update(node.names)
    return names


def decorator_reason(item: ast.FunctionDef, aliases: dict[str, str]) -> str:
    for decorator in item.decorator_list:
        if dotted(decorator, aliases) not in {
            "entrypoint",
            "workspace_libs.node_sdk.entrypoint",
        }:
            return "unsupported_decorator"
    return ""
