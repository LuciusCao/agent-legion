"""Lossless content identities for workspace ``_shared`` authoring (#1636)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from server.app.fs_dir_identity import open_dir_identity_at, require_dir_identity_at
from server.app.services.job_errors import ConflictError
from server.app.services.skill_edit_snapshot import shared_edit_snapshot
from server.app.services.skill_shared_generation import (
    SharedSnapshotMetadata,
    read_shared_snapshot_metadata,
)
from server.app.services.skill_shared_store import shared_edit_lock
from server.app.skills.skill_roots import workspace_skill_dir


def shared_materials_hash(files: list[tuple[str, str]]) -> str:
    document = json.dumps(sorted(files), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(document).hexdigest()


def shared_materials_snapshot_unlocked(
    shared_dir: Path, *, root_fd: int | None = None
) -> tuple[list[dict[str, Any]], str, SharedSnapshotMetadata]:
    files = (
        sorted(shared_edit_snapshot(shared_dir), key=lambda item: item["path"])
        if shared_dir.exists()
        else []
    )
    digest = shared_materials_hash([(item["path"], item["content"]) for item in files])
    return files, digest, read_shared_snapshot_metadata(shared_dir, root_fd=root_fd)


def require_shared_materials_base(
    shared_dir: Path,
    parent_fd: int,
    live: tuple[int, int] | None,
    expected: str | None,
    expected_generation: int | None,
) -> SharedSnapshotMetadata:
    """Unconditional PUT reads metadata only; expected action bases read the full CAS snapshot."""
    if live is None:
        actual = shared_materials_hash([])
        metadata = SharedSnapshotMetadata()
    else:
        with open_dir_identity_at(parent_fd, "_shared", live) as root_fd:
            if expected is None and expected_generation is None:
                metadata = read_shared_snapshot_metadata(shared_dir, root_fd=root_fd)
            else:
                _files, actual, metadata = shared_materials_snapshot_unlocked(
                    shared_dir, root_fd=root_fd
                )
        require_dir_identity_at(parent_fd, "_shared", live)
    if expected is not None and actual != expected:
        raise ConflictError("Shared materials changed; reload and retry")
    if expected_generation is not None and metadata.generation != expected_generation:
        raise ConflictError("Shared materials generation changed; reload and retry")
    return metadata


def shared_materials_snapshot(
    workspace_id: str, *, base_dir: Path | None = None
) -> tuple[list[dict[str, Any]], str, SharedSnapshotMetadata]:
    base = base_dir
    workspace_dir = workspace_skill_dir(workspace_id, base_dir=base)
    shared_dir = workspace_dir / "_shared"
    with shared_edit_lock(shared_dir, workspace_dir.parent):
        return shared_materials_snapshot_unlocked(shared_dir)
