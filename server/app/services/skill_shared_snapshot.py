"""Lossless content identities for workspace ``_shared`` authoring (#1636)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from server.app.fs_dir_identity import require_dir_identity_at
from server.app.services.job_errors import ConflictError
from server.app.services.skill_edit_snapshot import shared_edit_snapshot
from server.app.services.skill_shared_store import shared_edit_lock
from server.app.skills.skill_roots import workspace_skill_dir


def shared_materials_hash(files: list[tuple[str, str]]) -> str:
    document = json.dumps(sorted(files), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(document).hexdigest()


def shared_materials_snapshot_unlocked(shared_dir: Path) -> tuple[list[dict[str, Any]], str]:
    files = (
        sorted(shared_edit_snapshot(shared_dir), key=lambda item: item["path"])
        if shared_dir.exists()
        else []
    )
    return files, shared_materials_hash([(item["path"], item["content"]) for item in files])


def require_shared_materials_base(
    shared_dir: Path, parent_fd: int, live: tuple[int, int] | None, expected: str
) -> None:
    if live is None:
        actual = shared_materials_hash([])
    else:
        _files, actual = shared_materials_snapshot_unlocked(shared_dir)
        require_dir_identity_at(parent_fd, "_shared", live)
    if actual != expected:
        raise ConflictError("Shared materials changed; reload and retry")


def shared_materials_snapshot(
    workspace_id: str, *, base_dir: Path | None = None
) -> tuple[list[dict[str, Any]], str]:
    base = base_dir
    workspace_dir = workspace_skill_dir(workspace_id, base_dir=base)
    shared_dir = workspace_dir / "_shared"
    with shared_edit_lock(shared_dir, workspace_dir.parent):
        return shared_materials_snapshot_unlocked(shared_dir)
