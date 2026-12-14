"""Internal generation metadata swapped atomically with ``_shared`` (#1636)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from server.app.fs_dir_moves import require_no_symlink_entries
from server.app.fs_safety import DIRECTORY_FLAGS, open_regular_at, write_text_at
from server.app.services.skill_repo_edit import SkillEditValidationError

SHARED_SNAPSHOT_METADATA = "_agent-legion-snapshot.json"
_METADATA_LIMIT = 4096


@dataclass(frozen=True)
class SharedSnapshotMetadata:
    generation: int = 0
    request_id: str | None = None


def _invalid_metadata() -> SkillEditValidationError:
    return SkillEditValidationError(
        "Invalid shared snapshot metadata",
        [{"path": SHARED_SNAPSHOT_METADATA, "error": "metadata is unreadable or inconsistent"}],
    )


def read_shared_snapshot_metadata(
    shared_dir: Path, *, root_fd: int | None = None
) -> SharedSnapshotMetadata:
    path = shared_dir / SHARED_SNAPSHOT_METADATA
    try:
        os.lstat(path)
    except FileNotFoundError:
        return SharedSnapshotMetadata()
    except OSError as exc:
        raise _invalid_metadata() from exc
    try:
        directory = os.dup(root_fd) if root_fd is not None else os.open(shared_dir, DIRECTORY_FLAGS)
        try:
            with os.fdopen(open_regular_at(directory, SHARED_SNAPSHOT_METADATA), "rb") as handle:
                raw = handle.read(_METADATA_LIMIT + 1)
        finally:
            os.close(directory)
        if len(raw) > _METADATA_LIMIT:
            raise ValueError("metadata is oversized")
        document = json.loads(raw)
        if not isinstance(document, dict) or set(document) != {
            "version",
            "generation",
            "request_id",
        }:
            raise ValueError("metadata shape")
        generation = document["generation"]
        request_id = document["request_id"]
        if (
            document["version"] != 1
            or isinstance(generation, bool)
            or not isinstance(generation, int)
            or generation < 0
            or not (
                request_id is None
                or (
                    isinstance(request_id, str)
                    and len(request_id) == 32
                    and all(char in "0123456789abcdef" for char in request_id)
                )
            )
        ):
            raise ValueError("metadata values")
        return SharedSnapshotMetadata(generation=generation, request_id=request_id)
    except (OSError, UnicodeError, ValueError, TypeError, RecursionError) as exc:
        raise _invalid_metadata() from exc


def finalize_snapshot(staging_fd: int, generation: int, request_id: str | None) -> None:
    document = {
        "version": 1,
        "generation": generation,
        "request_id": request_id,
    }
    write_text_at(
        staging_fd,
        SHARED_SNAPSHOT_METADATA,
        json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n",
    )
    require_no_symlink_entries(staging_fd)
