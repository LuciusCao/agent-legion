from __future__ import annotations

from pathlib import Path

from server.app.fs_safety import PathEscapeError, resolve_within
from server.app.services.job_errors import NotFoundError


def resolve_skill_dir(base_dir: Path, skill_key: str) -> Path:
    """Resolve a skill without letting its canonical namespace change."""
    parts = skill_key.split("/")
    if len(parts) != 2 or not all(parts) or ".." in parts:
        raise NotFoundError("Invalid skill key")
    try:
        resolved_base = base_dir.resolve()
        resolved = resolve_within(base_dir, Path(*parts), allow_root=True)
    except (PathEscapeError, OSError, RuntimeError) as exc:
        raise NotFoundError("Invalid skill path") from exc
    relative = resolved.relative_to(resolved_base)
    if len(relative.parts) < 2 or relative.parts[0] != parts[0]:
        raise NotFoundError("Invalid skill path")

    current = base_dir
    linked = False
    for part in parts:
        current /= part
        linked = linked or current.is_symlink()
        if current.exists() and not current.is_dir():
            raise NotFoundError("Invalid skill path")
    if (linked or resolved.exists()) and not resolved.is_dir():
        raise NotFoundError("Invalid skill path")
    return resolved
