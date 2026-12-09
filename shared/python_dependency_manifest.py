"""Top-level import names exposed by a dependency manifest."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def manifest_top_level_modules(root: str, files: Sequence[Mapping[str, Any]]) -> frozenset[str]:
    prefix = "" if root == "." else f"{root}/"
    names: set[str] = set()
    for file in files:
        path = str(file["path"])
        if not path.startswith(prefix):
            continue
        relative = path[len(prefix) :]
        if not relative:
            continue
        first, separator, _remainder = relative.partition("/")
        if separator:
            if first.isidentifier():
                names.add(first)
        elif first.endswith(".py") and first[:-3].isidentifier():
            names.add(first[:-3])
    return frozenset(names)
