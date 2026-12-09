"""Pure-Python shared-resource declarations and materialization helpers."""

from __future__ import annotations

import hashlib
import json
import keyword
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from shared.import_roots import execution_entrypoint_module_names, import_root_module_names
from shared.material_cache import MaterializeError
from shared.python_dependency_manifest import manifest_top_level_modules

PYTHON_DEPENDENCY_FIELD = "python_dependency"
_RESOURCE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")
_PLATFORM_IMPORT_ROOTS = frozenset(
    {"config", "server", "shared", "workflow_nodes", "worker", "workspace_libs", "requests"}
)
_NATIVE_SUFFIXES = frozenset(
    {".a", ".dll", ".dylib", ".exe", ".lib", ".o", ".obj", ".pyc", ".pyd", ".so", ".whl"}
)
_REPO_ROOT = Path(__file__).resolve().parents[1]


def reserved_top_level_imports(import_roots: Iterable[Path] = ()) -> frozenset[str]:
    reserved = (
        frozenset(sys.stdlib_module_names)
        | _PLATFORM_IMPORT_ROOTS
        | execution_entrypoint_module_names()
        | import_root_module_names(_REPO_ROOT)
    )
    for import_root in import_roots:
        reserved |= import_root_module_names(import_root)
    return reserved


def normalize_python_dependency(
    value: Any, source: str, *, import_roots: Iterable[Path] = ()
) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != {"root", "imports"}:
        raise ValueError(f"{source} python_dependency must declare exactly root and imports")
    root = value.get("root")
    if not isinstance(root, str) or not root or root.strip() != root:
        raise ValueError(f"{source} python_dependency root must be a canonical directory")
    if root != ".":
        path = PurePosixPath(root)
        if (
            path.is_absolute()
            or "\\" in root
            or root.endswith("/")
            or any(ord(char) < 0x20 or ord(char) == 0x7F for char in root)
            or any(segment in ("", ".", "..") for segment in root.split("/"))
        ):
            raise ValueError(f"{source} python_dependency root is unsafe: {root!r}")
    raw_imports = value.get("imports")
    if not isinstance(raw_imports, list | tuple) or not raw_imports:
        raise ValueError(f"{source} python_dependency imports must be a non-empty list")
    imports: set[str] = set()
    reserved = reserved_top_level_imports(import_roots)
    for name in raw_imports:
        if (
            not isinstance(name, str)
            or not name.isidentifier()
            or keyword.iskeyword(name)
            or "." in name
        ):
            raise ValueError(f"{source} python_dependency import is not a top-level name: {name!r}")
        if name in reserved:
            raise ValueError(f"{source} python_dependency import shadows reserved name {name!r}")
        if name in imports:
            raise ValueError(f"{source} python_dependency contains duplicate import {name!r}")
        imports.add(name)
    return {"root": root, "imports": sorted(imports)}


def normalize_shared_resource_entries(
    value: Any, source: str, *, import_roots: Iterable[Path] = ()
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    if value is None:
        return [], {}
    if not isinstance(value, list | tuple):
        raise ValueError(f"{source} shared resource declaration must be a list")
    ids: list[str] = []
    dependencies: dict[str, dict[str, Any]] = {}
    used_imports: dict[str, str] = {}
    for item in value:
        resource_id: Any
        if isinstance(item, str):
            resource_id = item
            dependency = None
        elif isinstance(item, Mapping) and set(item) == {"resource_id", PYTHON_DEPENDENCY_FIELD}:
            resource_id = item.get("resource_id")
            dependency = normalize_python_dependency(
                item.get(PYTHON_DEPENDENCY_FIELD), source, import_roots=import_roots
            )
        else:
            raise ValueError(
                f"{source} shared resource entries must be stable ids or python dependency objects"
            )
        if (
            not isinstance(resource_id, str)
            or _RESOURCE_ID.fullmatch(resource_id) is None
            or resource_id.lower() == "latest"
        ):
            raise ValueError(f"{source} shared resource declaration has an invalid stable id")
        if resource_id in ids:
            raise ValueError(f"{source} shared resource declaration contains duplicate ids")
        ids.append(resource_id)
        if dependency is None:
            continue
        for name in dependency["imports"]:
            if name in used_imports:
                raise ValueError(
                    f"{source} top-level import {name!r} is declared by multiple resources"
                )
            used_imports[name] = resource_id
        dependencies[resource_id] = dependency
    return ids, dependencies


def validate_python_dependency_files(
    dependency: Mapping[str, Any],
    files: Sequence[Mapping[str, Any]],
    source: str,
    *,
    import_roots: Iterable[Path] = (),
) -> dict[str, Any]:
    normalized = normalize_python_dependency(dependency, source, import_roots=import_roots)
    root = normalized["root"]
    prefix = "" if root == "." else f"{root}/"
    paths = {str(file["path"]) for file in files}
    for path in paths:
        if not path.startswith(prefix):
            continue
        name = PurePosixPath(path).name.lower()
        if name.endswith(tuple(_NATIVE_SUFFIXES)) or ".so." in name or ".dylib." in name:
            raise ValueError(f"{source} python_dependency contains native or packaged code: {path}")
    for name in normalized["imports"]:
        module = f"{prefix}{name}.py"
        package = f"{prefix}{name}/__init__.py"
        if module not in paths and package not in paths:
            raise ValueError(
                f"{source} python_dependency is missing import {name!r} under {root!r}"
            )
    undeclared = manifest_top_level_modules(root, files).difference(normalized["imports"])
    if undeclared:
        raise ValueError(
            f"{source} python_dependency exposes undeclared top-level modules:"
            f" {', '.join(sorted(undeclared))}"
        )
    return normalized


def python_dependency_cache_address(
    manifest_hash: str, files_address: str, dependency: Mapping[str, Any]
) -> str:
    normalized = normalize_python_dependency(dependency, "python dependency cache")
    encoded = json.dumps(
        {
            "format": "shared-resource-python-dependency-v1",
            "manifest_hash": str(manifest_hash),
            "files_address": str(files_address),
            "dependency": normalized,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def python_dependency_roots(resources: Mapping[str, Any] | None) -> list[Path]:
    roots: list[Path] = []
    materialized = resources or {}
    for resource_id in sorted(materialized):
        resource = materialized[resource_id]
        if not isinstance(resource, Mapping):
            raise MaterializeError("shared resource materialization is invalid")
        dependency = resource.get(PYTHON_DEPENDENCY_FIELD)
        if dependency is None:
            continue
        try:
            normalized = normalize_python_dependency(dependency, f"resource {resource_id}")
            base = Path(str(resource["path"]))
            candidate = (
                base if normalized["root"] == "." else base.joinpath(*normalized["root"].split("/"))
            )
            if base.is_symlink() or candidate.is_symlink() or not candidate.is_dir():
                raise OSError("dependency root is not a regular directory")
            if not candidate.resolve().is_relative_to(base.resolve()):
                raise OSError("dependency root escapes the resource tree")
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise MaterializeError(
                f"python dependency root is unavailable for shared resource {resource_id}"
            ) from exc
        roots.append(candidate)
    return roots
