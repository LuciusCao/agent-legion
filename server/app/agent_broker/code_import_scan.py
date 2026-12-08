"""Static import-closure scan used by code Worker eligibility."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

_ALLOWED_REPO_ROOTS = frozenset({"workspace_libs"})
_ALLOWED_THIRD_PARTY_ROOTS = frozenset({"requests"})


def _imports(tree: ast.Module) -> list[tuple[str, int, list[str]]]:
    found: list[tuple[str, int, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((alias.name, 0, []) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append((node.module, node.level, [alias.name for alias in node.names]))
    return found


def _has_dynamic_import(tree: ast.Module) -> bool:
    for element in ast.walk(tree):
        if isinstance(element, (ast.Import, ast.ImportFrom)):
            names = [alias.name for alias in element.names]
            if isinstance(element, ast.ImportFrom):
                names.append(element.module or "")
            if any(name.split(".")[0] == "importlib" for name in names):
                return True
        elif isinstance(element, ast.Call):
            if isinstance(element.func, ast.Name) and element.func.id == "__import__":
                return True
    return False


def _resolve(repo_root: Path, module: str) -> Path | None:
    parts = module.split(".")
    package = repo_root.joinpath(*parts, "__init__.py")
    if package.is_file():
        return package
    source = repo_root.joinpath(*parts).with_suffix(".py")
    if source.is_file():
        return source
    return None


def scan_imports(code_text: str, repo_root: Path, python_imports: frozenset[str]) -> bool:
    try:
        entry_tree = ast.parse(code_text)
    except SyntaxError:
        return False
    if _has_dynamic_import(entry_tree):
        return False
    allowed = (
        set(sys.stdlib_module_names)
        | _ALLOWED_REPO_ROOTS
        | _ALLOWED_THIRD_PARTY_ROOTS
        | python_imports
    )
    visited: set[Path] = set()
    stack: list[tuple[ast.Module, Path | None]] = [(entry_tree, None)]
    while stack:
        tree, path = stack.pop()
        if path is not None:
            if path in visited:
                continue
            visited.add(path)
        for module, level, names in _imports(tree):
            if level != 0:
                continue
            root = module.split(".")[0]
            if root not in allowed:
                return False
            if root in _ALLOWED_REPO_ROOTS:
                candidates = [_resolve(repo_root, module)]
                candidates.extend(_resolve(repo_root, f"{module}.{name}") for name in names)
                for resolved in candidates:
                    if resolved is not None and resolved not in visited:
                        try:
                            subtree = ast.parse(resolved.read_text(encoding="utf-8"))
                        except (OSError, SyntaxError):
                            return False
                        if _has_dynamic_import(subtree):
                            return False
                        stack.append((subtree, resolved))
    return True
