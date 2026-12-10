"""Host materialization and immutable identity for one Agent material input."""

from __future__ import annotations

import hashlib
import os
import stat
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from server.app.services.material_cache import (
    _ready_row,
    _require_storage,
    input_document,
    open_verified_stream,
)
from server.app.storage import ObjectStorage
from server.app.workflows.agent_material import MATERIAL_MANIFEST_KEY
from server.app.workflows.schema import WorkflowNode
from shared.material_cache import (
    MaterializeError,
    cache_file_path,
    material_cache_address,
    materialize_stream,
)

_IDENTITY_FIELDS = (
    "material_id",
    "filename",
    "content_type",
    "size_bytes",
    "content_hash",
    "upload_generation",
)


def _actual_sha256(path: Path, *, expected_hash: str, expected_size: int) -> str:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise MaterializeError(f"material cache path is not a regular file: {path}")
        if info.st_size != expected_size:
            raise MaterializeError(
                f"material cache size {info.st_size} does not match the recorded size {expected_size}"
            )
        digest = hashlib.sha256()
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
    finally:
        os.close(descriptor)
    actual = digest.hexdigest()
    if actual != expected_hash:
        raise MaterializeError(
            f"material cache sha256 does not match the verified content hash {expected_hash}"
        )
    return actual


def _hash_marker(final: Path) -> Path:
    return final.with_name(f".{final.name}.material-sha256")


def _write_hash_marker(marker: Path, digest: str) -> None:
    temporary = marker.with_name(f"{marker.name}.{os.getpid()}.{uuid.uuid4().hex}.part")
    try:
        temporary.write_text(f"{digest}\n", encoding="ascii")
        os.replace(temporary, marker)
    finally:
        temporary.unlink(missing_ok=True)


def _marker_hit(marker: Path) -> Callable[[Path], bool]:
    return lambda _path: marker.is_file()


def _marker_download(marker: Path) -> Callable[[str], None]:
    return lambda digest: _write_hash_marker(marker, digest)


def _materialize_host(
    connect_source: Any,
    cache_root: Path,
    workspace_id: str,
    job: Mapping[str, Any],
    storage: ObjectStorage | None,
) -> dict[str, Any]:
    row = _ready_row(connect_source, workspace_id, input_document(job))
    material_id = str(row["id"])
    storage = _require_storage(storage, material_id)
    content_hash = str(row.get("content_hash") or "")
    size_bytes = int(row.get("size_bytes") or 0)
    object_etag = str(row.get("object_etag") or "")
    generation = int(row["upload_generation"])
    address = material_cache_address(material_id, content_hash, generation)
    final = cache_file_path(cache_root, address)
    marker = None if content_hash else _hash_marker(final)
    try:
        path = materialize_stream(
            cache_root,
            address,
            lambda: open_verified_stream(
                storage, str(row["storage_key"]), object_etag, f"material {material_id}"
            ),
            expected_sha256=content_hash,
            expected_size=size_bytes,
            pin=(marker,) if marker is not None else None,
            hit_predicate=_marker_hit(marker) if marker is not None else None,
            on_download=_marker_download(marker) if marker is not None else None,
        )
        verified_hash = (
            marker.read_text(encoding="ascii").strip() if marker is not None else content_hash
        )
    except MaterializeError:
        raise
    except Exception as exc:
        # #204 broad-except audit: convert-with-context, never swallow. The
        # storage/cache/marker failure families all mean this material cannot
        # be identified safely; the chained exception preserves the root cause.
        raise MaterializeError(
            f"failed to materialize Agent material {material_id}: {exc}"
        ) from exc
    return {
        "material_id": material_id,
        "filename": str(row.get("filename") or ""),
        "content_type": str(row.get("content_type") or ""),
        "size_bytes": size_bytes,
        "content_hash": content_hash,
        "upload_generation": generation,
        "path": str(path),
        "cache_sha256": verified_hash,
    }


def freeze_agent_material(
    manifest: dict[str, Any],
    *,
    node: WorkflowNode,
    runtime: str,
    workspace_id: str,
    job: Mapping[str, Any],
    connect_source: Any,
    cache_root: Path,
    storage: ObjectStorage | None,
) -> dict[str, Any] | None:
    """Materialize on the Host and persist identity only, never its local path."""
    if not node.material:
        return None
    if runtime != "velites":
        raise ValueError(f"Node {node.key}.material requires the velites runtime")
    if input_document(job).get("type") != "material":
        raise ValueError(f"Node {node.key}.material requires one ordinary material job input")
    try:
        block = _materialize_host(connect_source, cache_root, workspace_id, job, storage)
        actual = _actual_sha256(
            Path(block["path"]),
            expected_hash=str(block["cache_sha256"]),
            expected_size=int(block["size_bytes"]),
        )
    except (MaterializeError, OSError) as exc:
        raise ValueError(f"failed to prepare Agent material input: {exc}") from exc
    identity = {key: block[key] for key in _IDENTITY_FIELDS}
    identity.update({"version": 1, "sha256": actual})
    manifest[MATERIAL_MANIFEST_KEY] = identity
    return block
