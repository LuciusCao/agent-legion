"""Host-side file and directory verification for shared resources."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from shared.material_cache import MaterializeError


def verify_file(path: Path, file: Mapping[str, Any]) -> None:
    digest = hashlib.sha256()
    size = 0
    try:
        if path.is_symlink() or not path.is_file():
            raise OSError("not a regular file")
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
                size += len(chunk)
    except OSError as exc:
        raise MaterializeError(f"shared resource file is unavailable: {file['path']}") from exc
    if size != int(file["size_bytes"]) or digest.hexdigest() != str(file["sha256"]):
        raise MaterializeError(f"shared resource file hash/size mismatch: {file['path']}")


def verify_tree(tree: Path, files: Sequence[Mapping[str, Any]]) -> None:
    if tree.is_symlink() or not tree.is_dir():
        raise MaterializeError("shared resource directory is unavailable")
    actual: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(tree, followlinks=False):
        for name in dirnames + filenames:
            if (Path(dirpath) / name).is_symlink():
                raise MaterializeError("shared resource directory contains a symlink")
        for name in filenames:
            actual.add((Path(dirpath) / name).relative_to(tree).as_posix())
    if actual != {str(file["path"]) for file in files}:
        raise MaterializeError("shared resource directory does not match its manifest")
    for file in files:
        verify_file(tree / str(file["path"]), file)
