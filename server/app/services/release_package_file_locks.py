"""Cross-process per-package snapshot and ZIP lifecycle locks (#120)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from filelock import FileLock


def release_package_file_lock(packages_dir: Path, workspace_id: str, package_id: int) -> FileLock:
    """Return the stable lock shared by snapshot attempts, rebuild and terminal cleanup.

    Lock files are intentionally retained: unlinking one would let waiters lock a
    different inode and silently split the mutual-exclusion domain.
    """
    lock_dir = packages_dir / ".locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    workspace = hashlib.sha256(workspace_id.encode("utf-8")).hexdigest()[:16]
    return FileLock(str(lock_dir / f"{workspace}-{package_id}.lock"), is_singleton=True)
