"""Identity-checked apply/cleanup helpers for the shared-material swap."""

from __future__ import annotations

import os
from pathlib import Path

from server.app.fs_dir_moves import promote_dir_at, remove_tree_at, retire_dir_at
from server.app.services.skill_shared_store import SharedMaterialWriteError


def apply_shared_swap(
    parent_fd: int,
    staging_name: str,
    staged: tuple[int, int],
    retired_name: str,
    live: tuple[int, int] | None,
    target_name: str,
) -> tuple[bool, bool, OSError | None]:
    retired_owned = keep_retired = False
    if live is not None:
        retire_dir_at(parent_fd, target_name, live, retired_name)
        retired_owned = True
    try:
        promote_dir_at(parent_fd, staging_name, staged, target_name)
    except OSError as exc:
        if retired_owned and live is not None:
            try:
                promote_dir_at(parent_fd, retired_name, live, target_name)
            except OSError as restore_exc:
                return True, True, restore_exc
        return retired_owned, keep_retired, exc
    return retired_owned, keep_retired, None


def shared_swap_error(
    shared_dir: Path, retired_name: str, keep_retired: bool, exc: OSError
) -> SharedMaterialWriteError:
    detail = f"shared materials write failed: {exc}"
    if keep_retired:
        retired = shared_dir.parent / retired_name
        detail += f"; the previous state is preserved at {retired} for manual recovery"
    return SharedMaterialWriteError(detail)


def cleanup_shared_swap(
    parent_fd: int | None,
    staging_name: str,
    staged: tuple[int, int] | None,
    retired_name: str,
    retired_id: tuple[int, int] | None,
) -> None:
    if parent_fd is None:
        return
    for name, identity in ((staging_name, staged), (retired_name, retired_id)):
        if identity is not None:
            remove_tree_at(parent_fd, name, identity)
    os.close(parent_fd)
