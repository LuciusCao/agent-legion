"""Host materialization of exact shared-resource pins."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Any, BinaryIO

from server.app.storage import ObjectStorage
from server.app.workflows.python_resource_runtime import python_dependency_address
from server.app.workflows.shared_resource_verification import verify_file, verify_tree
from shared.material_bundle import assemble_bundle_tree, bundle_address
from shared.material_cache import MaterializeError, cache_file_path, materialize_stream
from shared.python_dependencies import PYTHON_DEPENDENCY_FIELD


def _storage(storage: ObjectStorage | None) -> ObjectStorage:
    if storage is None:
        raise MaterializeError("shared resource storage is not configured on this instance")
    return storage


def _open(storage: ObjectStorage, file: Mapping[str, Any]) -> BinaryIO:
    return storage.open_stream(str(file["storage_key"]))


def materialize_resource_pins(
    pins: list[Mapping[str, Any]],
    cache_root: Path,
    storage: ObjectStorage | None,
    *,
    materials: Mapping[str, Any] | None = None,
    python_dependencies: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Materialize only explicit job pins; no selection/latest lookup exists here."""
    if not pins:
        if python_dependencies:
            raise MaterializeError("python dependency declaration has no resource pin")
        return {}
    object_storage = _storage(storage)
    dependencies = dict(python_dependencies or {})
    prepared: list[tuple[Mapping[str, Any], list[dict[str, Any]], str]] = []
    pinned: set[Path] = set()
    if materials and materials.get("path"):
        pinned.add(Path(str(materials["path"])))
        for entry in materials.get("entries") or []:
            if address := str(entry.get("cache_address") or entry.get("content_hash") or ""):
                pinned.add(cache_file_path(cache_root, address))
    for pin in pins:
        resource_id = str(pin["resource_id"])
        files = list(pin["files"])
        manifest = [(str(file["sha256"]), str(file["path"])) for file in files]
        files_address = bundle_address(manifest)
        address = files_address
        if resource_id in dependencies:
            address, dependencies[resource_id] = python_dependency_address(
                pin, files, files_address, dependencies[resource_id]
            )
        prepared.append((pin, files, address))
        pinned.update(cache_file_path(cache_root, sha256) for sha256, _ in manifest)
        pinned.add(cache_file_path(cache_root, address))
    if not set(dependencies).issubset({str(pin["resource_id"]) for pin in pins}):
        raise MaterializeError("python dependency declaration does not match resource pins")

    result: dict[str, dict[str, Any]] = {}
    for pin, files, address in prepared:
        materialized: list[tuple[Path, str]] = []
        for file in files:
            try:
                path = materialize_stream(
                    cache_root,
                    str(file["sha256"]),
                    partial(_open, object_storage, file),
                    expected_sha256=str(file["sha256"]),
                    expected_size=int(file["size_bytes"]),
                    pin=pinned,
                )
            except MaterializeError:
                raise
            except Exception as exc:
                # #204 broad-except audit: normalize the mixed object-store/cache failure
                # surface with resource context; the original exception stays chained.
                raise MaterializeError(
                    f"failed to materialize shared resource file {file['path']}: {exc}"
                ) from exc
            verify_file(path, file)
            materialized.append((path, str(file["path"])))
        tree = assemble_bundle_tree(cache_root, address, materialized)
        verify_tree(tree, files)
        public_files: list[dict[str, Any]] = []
        for file in files:
            local_path = tree / str(file["path"])
            verify_file(local_path, file)
            public_files.append(
                {
                    "path": str(file["path"]),
                    "local_path": str(local_path),
                    "sha256": str(file["sha256"]),
                    "size_bytes": int(file["size_bytes"]),
                    "content_type": str(file["content_type"]),
                }
            )
        resource_id = str(pin["resource_id"])
        result[resource_id] = {
            "resource_id": resource_id,
            "version": int(pin["version"]),
            "manifest_hash": str(pin["manifest_hash"]),
            "path": str(tree),
            "files": public_files,
            **(
                {PYTHON_DEPENDENCY_FIELD: dict(dependencies[resource_id])}
                if resource_id in dependencies
                else {}
            ),
        }
    return result
