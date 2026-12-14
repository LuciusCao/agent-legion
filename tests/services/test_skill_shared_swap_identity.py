"""#1097: the ``_shared`` swap checks identity, never follows links.

Decision table (checkpoint × state of ``_shared``), one parametrized case
per cell. Checkpoints: the snapshot taken under the lock, the descriptor
opened for the residue carry, the re-check right before the retiring
rename, and the residual window between that re-check and the rename
(caught by the post-move verification). Every mismatch fails closed with
``SharedMaterialWriteError``; nothing outside the tree is read, moved or
removed, and no staging/retired leftovers stay behind.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from server.app import fs_dir_moves, fs_safety
from server.app.services import skill_shared_swap, skill_shared_swap_cleanup
from server.app.services.skill_repo_edit import SkillEditValidationError
from server.app.services.skill_shared_generation import SHARED_SNAPSHOT_METADATA
from server.app.services.skill_shared_snapshot import shared_materials_snapshot_unlocked
from server.app.services.skill_shared_store import SharedMaterialWriteError
from server.app.services.skill_shared_swap import write_shared_materials

pytestmark = pytest.mark.no_db

_PYC = b"\xcb\r\r\n\x00\x00\x00\x00bytecode"
_MAP = json.dumps({"version": 1, "materials": []})
_PAYLOAD = [("map.json", _MAP), ("scripts/common.py", "X = 2\n")]


def _tree(root: Path, marker: str) -> Path:
    (root / "scripts" / "__pycache__").mkdir(parents=True)
    (root / "map.json").write_text(_MAP, encoding="utf-8")
    (root / "scripts" / "common.py").write_text(f"{marker}\n", encoding="utf-8")
    (root / "scripts" / "__pycache__" / f"{marker}.cpython-312.pyc").write_bytes(_PYC)
    return root


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.name != SHARED_SNAPSHOT_METADATA
    }


@pytest.fixture
def layout(tmp_path: Path) -> dict[str, Path]:
    ws = tmp_path / "ws"
    ws.mkdir()
    return {
        "ws": ws,
        "shared": ws / "_shared",
        "outside": _tree(tmp_path / "outside", "outside"),
        "other": _tree(tmp_path / "other", "other"),
        "moved": tmp_path / "moved-away",
    }


def _replace(layout: dict[str, Path], kind: str) -> None:
    """Out-of-band replacement of the live ``_shared`` (the real dir is
    moved aside so the test can prove it was never touched)."""
    os.rename(layout["shared"], layout["moved"])
    if kind == "symlink":
        layout["shared"].symlink_to(layout["outside"], target_is_directory=True)
    else:
        os.rename(layout["other"], layout["shared"])


def _no_leftovers(ws: Path) -> None:
    assert not [p.name for p in ws.iterdir() if p.name.startswith("_shared.")]


def test_normal_directory_swaps_and_carries_residue(layout: dict[str, Path]) -> None:
    _tree(layout["shared"], "live")
    write_shared_materials(layout["shared"], _PAYLOAD, layout["ws"])
    shared = layout["shared"]
    assert (shared / "scripts" / "common.py").read_text(encoding="utf-8") == "X = 2\n"
    assert (shared / "scripts" / "__pycache__" / "live.cpython-312.pyc").read_bytes() == _PYC
    _no_leftovers(layout["ws"])


def test_absent_directory_is_a_first_write(layout: dict[str, Path]) -> None:
    write_shared_materials(layout["shared"], _PAYLOAD, layout["ws"])
    assert sorted(_snapshot(layout["shared"])) == ["map.json", "scripts/common.py"]
    _no_leftovers(layout["ws"])


def test_unconditional_overwrite_does_not_validate_legacy_tree_against_new_payload(
    layout: dict[str, Path],
) -> None:
    shared = _tree(layout["shared"], "live")
    (shared / "notes.md").write_text("legacy root note\n", encoding="utf-8")
    (shared / "docs").mkdir()
    (shared / "docs" / "guide.md").write_text("legacy guide\n", encoding="utf-8")

    write_shared_materials(shared, _PAYLOAD, layout["ws"])

    assert (shared / "scripts" / "common.py").read_text(encoding="utf-8") == "X = 2\n"
    assert not (shared / "notes.md").exists()
    assert not (shared / "docs").exists()
    _no_leftovers(layout["ws"])


def test_symlinked_workspace_dir_is_a_trusted_anchor(
    layout: dict[str, Path], tmp_path: Path
) -> None:
    """The parent is opened once and followed (like fs_safety's root):
    a deployment that symlinks the workspace skill dir keeps working."""
    real = tmp_path / "real-ws"
    real.mkdir()
    _tree(real / "_shared", "live")
    link = tmp_path / "linked-ws"
    link.symlink_to(real, target_is_directory=True)
    write_shared_materials(link / "_shared", _PAYLOAD, tmp_path)
    assert (real / "_shared" / "scripts" / "common.py").read_text(encoding="utf-8") == "X = 2\n"
    _no_leftovers(real)


@pytest.mark.parametrize("kind", ["symlink", "file", "dangling-symlink"])
def test_live_name_that_is_not_a_real_directory_fails_closed(
    layout: dict[str, Path], kind: str
) -> None:
    shared, before = layout["shared"], _snapshot(layout["outside"])
    if kind == "symlink":
        shared.symlink_to(layout["outside"], target_is_directory=True)
    elif kind == "dangling-symlink":
        shared.symlink_to(layout["ws"] / "missing", target_is_directory=True)
    else:
        shared.write_text("not a dir", encoding="utf-8")
    with pytest.raises(SharedMaterialWriteError, match="not a real directory"):
        write_shared_materials(shared, _PAYLOAD, layout["ws"])
    assert os.path.lexists(shared) and (shared.is_symlink() or kind == "file")
    assert _snapshot(layout["outside"]) == before
    _no_leftovers(layout["ws"])


def _swap_before(
    monkeypatch: pytest.MonkeyPatch, module: object, name: str, action: Callable[[], None]
) -> None:
    real = getattr(module, name)

    def wrapped(*args, **kwargs):
        action()
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, wrapped)


def _swap_after(
    monkeypatch: pytest.MonkeyPatch, module: object, name: str, action: Callable[[], None]
) -> None:
    real = getattr(module, name)

    def wrapped(*args, **kwargs):
        result = real(*args, **kwargs)
        action()
        return result

    monkeypatch.setattr(module, name, wrapped)


# checkpoint → how the replacement is injected (module, function, before/after)
_CHECKPOINTS = {
    # Between the lstat snapshot and the O_NOFOLLOW open for the carry.
    "before-carry-open": (skill_shared_swap, "open_dir_identity_at", _swap_before),
    # While the carry walks the pinned descriptor: reads stay on the
    # snapshot, the re-check before the rename refuses the move.
    "during-carry": (skill_shared_swap, "carry_build_residue", _swap_before),
    # Residual window: after the pre-rename re-check, before the rename —
    # the post-move verification catches it and moves the entry back.
    "after-recheck": (fs_dir_moves, "require_dir_identity_at", _swap_after),
}


@pytest.mark.parametrize("kind", ["symlink", "other-directory"])
@pytest.mark.parametrize("checkpoint", sorted(_CHECKPOINTS))
def test_replacement_after_the_snapshot_fails_closed(
    layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch, checkpoint: str, kind: str
) -> None:
    _tree(layout["shared"], "live")
    original = _snapshot(layout["shared"])
    outside_before = _snapshot(layout["outside"])
    other_before = _snapshot(layout["other"])
    module, name, inject = _CHECKPOINTS[checkpoint]
    inject(monkeypatch, module, name, lambda: _replace(layout, kind))

    # A symlink trips O_NOFOLLOW / the lstat type check, another directory
    # the (st_dev, st_ino) comparison — both are the same fail-closed error.
    with pytest.raises(SharedMaterialWriteError, match="shared materials write failed"):
        write_shared_materials(layout["shared"], _PAYLOAD, layout["ws"])

    shared = layout["shared"]
    # The replacement is back (or still) in place, untouched; nothing was
    # promoted over it and nothing outside the tree changed.
    if kind == "symlink":
        assert shared.is_symlink()
        assert _snapshot(layout["outside"]) == outside_before
    else:
        assert not shared.is_symlink()
        assert _snapshot(shared) == other_before
    assert _snapshot(layout["outside"]) == outside_before
    # The real previous dir (moved aside out of band) is intact.
    assert _snapshot(layout["moved"]) == original
    _no_leftovers(layout["ws"])


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "symlinked-pycache-dir"])
def test_residue_carry_copies_only_single_link_regular_files(
    layout: dict[str, Path], kind: str
) -> None:
    shared = _tree(layout["shared"], "live")
    secret = layout["outside"] / "scripts" / "__pycache__" / "outside.cpython-312.pyc"
    pycache = shared / "scripts" / "__pycache__"
    if kind == "symlink":
        (pycache / "bad.pyc").symlink_to(secret)
    elif kind == "hardlink":
        os.link(secret, pycache / "bad.pyc")
    elif kind == "fifo":
        os.mkfifo(pycache / "bad.pyc")
    else:
        os.makedirs(shared / "refs")
        (shared / "refs" / "__pycache__").symlink_to(secret.parent, target_is_directory=True)
    write_shared_materials(shared, [*_PAYLOAD, ("refs/a.md", "a\n")], layout["ws"])
    assert (pycache / "live.cpython-312.pyc").read_bytes() == _PYC
    assert not os.path.lexists(pycache / "bad.pyc")
    assert not os.path.lexists(shared / "refs" / "__pycache__")
    assert secret.read_bytes() == _PYC
    _no_leftovers(layout["ws"])


@pytest.mark.parametrize("restore_fails", [False, True])
def test_promote_failure_restores_or_preserves_the_verified_previous_dir(
    layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch, restore_fails: bool
) -> None:
    """The fd-relative promote/restore keep the codex R4 guard: a failed
    promote restores the retired dir; if the restore fails too, the
    retired dir (proven to be the previous live dir) stays on disk."""
    _tree(layout["shared"], "live")
    original = _snapshot(layout["shared"])
    real_rename = fs_dir_moves.rename_at

    def flaky_rename(parent: int, source: str, target: str) -> None:
        if ".tmp-" in source or (restore_fails and ".old-" in source):
            raise OSError("rename refused")
        real_rename(parent, source, target)

    monkeypatch.setattr(fs_dir_moves, "rename_at", flaky_rename)
    with pytest.raises(SharedMaterialWriteError) as caught:
        write_shared_materials(layout["shared"], _PAYLOAD, layout["ws"])
    leftovers = [p for p in layout["ws"].iterdir() if p.name.startswith("_shared.")]
    if restore_fails:
        [retired] = leftovers
        assert retired.name.startswith("_shared.old-")
        assert str(retired) in str(caught.value)
        assert _snapshot(retired) == original
        assert not os.path.lexists(layout["shared"])
    else:
        assert leftovers == []
        assert _snapshot(layout["shared"]) == original


# --- codex R1 (PR #1242): staging and target identity, removal by identity ---


def _entry(ws: Path, prefix: str) -> Path:
    [entry] = [p for p in ws.iterdir() if p.name.startswith(prefix)]
    return entry


@pytest.mark.parametrize("kind", ["symlink", "other-directory"])
def test_staging_replaced_before_the_lock_is_never_published(
    layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The staging dir's identity is pinned at creation: a replacement
    swapped in under its name is refused, not published — and not deleted."""
    _tree(layout["shared"], "live")
    original, other_before = _snapshot(layout["shared"]), _snapshot(layout["other"])

    def swap_staging() -> None:
        staging = _entry(layout["ws"], "_shared.tmp-")
        os.rename(staging, layout["moved"])
        if kind == "symlink":
            staging.symlink_to(layout["other"], target_is_directory=True)
        else:
            os.rename(layout["other"], staging)

    _swap_before(monkeypatch, skill_shared_swap, "shared_edit_lock", swap_staging)
    with pytest.raises(SharedMaterialWriteError):
        write_shared_materials(layout["shared"], _PAYLOAD, layout["ws"])
    assert _snapshot(layout["shared"]) == original  # live dir restored
    replacement = _entry(layout["ws"], "_shared.tmp-")
    assert replacement.is_symlink() == (kind == "symlink")
    assert _snapshot(replacement.resolve()) == other_before  # foreign data intact


@pytest.mark.parametrize("kind", ["empty-directory", "other-directory", "symlink"])
def test_target_appearing_before_promote_fails_closed_and_keeps_previous(
    layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Promote requires an absent target: an entry created after the live
    dir was retired is never overwritten; the restore is refused for the
    same reason, so the verified previous dir is preserved and named."""
    _tree(layout["shared"], "live")
    original, other_before = _snapshot(layout["shared"]), _snapshot(layout["other"])

    def create_target() -> None:
        if kind == "empty-directory":
            layout["shared"].mkdir()
        elif kind == "other-directory":
            os.rename(layout["other"], layout["shared"])
        else:
            layout["shared"].symlink_to(layout["other"], target_is_directory=True)

    _swap_after(monkeypatch, skill_shared_swap_cleanup, "retire_dir_at", create_target)
    with pytest.raises(SharedMaterialWriteError, match="manual recovery") as caught:
        write_shared_materials(layout["shared"], _PAYLOAD, layout["ws"])
    retired = _entry(layout["ws"], "_shared.old-")
    assert str(retired) in str(caught.value)
    assert _snapshot(retired) == original
    if kind == "empty-directory":
        assert _snapshot(layout["shared"]) == {}
    else:
        assert _snapshot(layout["shared"].resolve()) == other_before
    assert not [p for p in layout["ws"].iterdir() if p.name.startswith("_shared.tmp-")]


@pytest.mark.parametrize("swapped", ["staging-name", "retired-name"])
def test_cleanup_never_empties_a_directory_swapped_in_after_promote(
    layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch, swapped: str
) -> None:
    """Cleanup removes by identity: a foreign directory placed under the
    vacated staging name, or swapped for the retired dir, keeps its content."""
    _tree(layout["shared"], "live")
    other_before = _snapshot(layout["other"])
    names: dict[str, str] = {}
    real_promote = skill_shared_swap_cleanup.promote_dir_at

    def promote(parent: int, source: str, expected, target: str) -> None:
        real_promote(parent, source, expected, target)
        names["staging"] = source
        retired = _entry(layout["ws"], "_shared.old-")
        if swapped == "staging-name":
            os.rename(layout["other"], layout["ws"] / source)
        else:
            os.rename(retired, layout["moved"])
            os.rename(layout["other"], retired)

    monkeypatch.setattr(skill_shared_swap_cleanup, "promote_dir_at", promote)
    write_shared_materials(layout["shared"], _PAYLOAD, layout["ws"])
    assert (layout["shared"] / "scripts" / "common.py").read_text(encoding="utf-8") == "X = 2\n"
    prefix = "_shared.tmp-" if swapped == "staging-name" else "_shared.old-"
    assert _snapshot(_entry(layout["ws"], prefix)) == other_before


# --- #1254: staging writes never follow a swapped-in symlink ---


def _staging(layout: dict[str, Path]) -> Path:
    return _entry(layout["ws"], "_shared.tmp-")


def _link_scripts_to_outside(layout: dict[str, Path]) -> None:
    """Out-of-band swap of the staging ``scripts`` subdir for a symlink."""
    staging = _staging(layout)
    scripts = staging / "scripts"
    if scripts.is_dir() and not scripts.is_symlink():
        os.rename(scripts, layout["moved"])
    scripts.symlink_to(layout["outside"] / "scripts", target_is_directory=True)


@pytest.mark.parametrize("attack", ["link-before-walk", "link-before-create"])
@pytest.mark.parametrize("first_write", [False, True])
def test_staging_subdir_swapped_for_symlink_fails_closed(
    layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch, attack: str, first_write: bool
) -> None:
    """The mkdir→write window in staging (codex R3 P1 on #1242 → #1254).

    link-before-walk: the subdir is a symlink when the component walk
    reaches it — ``open_dir_beneath``'s O_NOFOLLOW open fails closed.
    link-before-create: the swap lands between the walk and the file
    create — the write goes to the PINNED real directory (never through
    the link), and the pre-promote fwalk refuses to publish a tree
    containing a symlink. Either way: fail closed, nothing outside the
    tree changes, the live dir is untouched (or stays absent), nothing is
    promoted.
    """
    if not first_write:
        _tree(layout["shared"], "live")
        original = _snapshot(layout["shared"])
    outside_before = _snapshot(layout["outside"])
    attacked = False

    if attack == "link-before-walk":
        real_beneath = fs_safety.open_dir_beneath

        def beneath(root, parts, **kwargs):
            nonlocal attacked
            if parts:  # the walk into scripts/ — plant the link first
                attacked = True
                _link_scripts_to_outside(layout)
            return real_beneath(root, parts, **kwargs)

        monkeypatch.setattr(fs_safety, "open_dir_beneath", beneath)
    else:
        real_create = fs_safety.create_new_at

        def create(parent: int, name: str, mode: int = 0o600) -> int:
            nonlocal attacked
            if name == "common.py":  # walked into scripts/ — swap it now
                attacked = True
                _link_scripts_to_outside(layout)
            return real_create(parent, name, mode)

        monkeypatch.setattr(fs_safety, "create_new_at", create)

    with pytest.raises(SharedMaterialWriteError, match="shared materials write failed"):
        write_shared_materials(layout["shared"], _PAYLOAD, layout["ws"])

    assert attacked  # the injection fired — a vacuous pass is a broken test
    # The outside tree the link points at is byte-identical: the write
    # never went through the link.
    assert _snapshot(layout["outside"]) == outside_before
    if attack == "link-before-create":
        # ...it landed in the pinned real directory instead.
        assert (layout["moved"] / "common.py").read_text(encoding="utf-8") == "X = 2\n"
    if first_write:
        assert not os.path.lexists(layout["shared"])  # nothing promoted
    else:
        assert _snapshot(layout["shared"]) == original  # live dir untouched
    _no_leftovers(layout["ws"])


def test_symlinked_workspace_anchor_supports_repeated_versioned_writes(
    layout: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tmp_path / "real-ws"
    real.mkdir()
    _tree(real / "_shared", "live")
    link = tmp_path / "linked-ws"
    link.symlink_to(real, target_is_directory=True)
    from server.app.services import skill_shared_snapshot as snapshot_module

    real_metadata = snapshot_module.read_shared_snapshot_metadata
    pinned_reads = 0

    def checked_metadata(shared_dir: Path, *, root_fd: int | None = None):
        nonlocal pinned_reads
        assert root_fd is not None
        assert os.fstat(root_fd).st_ino == shared_dir.stat().st_ino
        pinned_reads += 1
        return real_metadata(shared_dir, root_fd=root_fd)

    monkeypatch.setattr(snapshot_module, "read_shared_snapshot_metadata", checked_metadata)
    write_shared_materials(link / "_shared", _PAYLOAD, tmp_path)
    write_shared_materials(
        link / "_shared",
        [("map.json", _MAP), ("scripts/common.py", "X = 3\n")],
        tmp_path,
    )
    assert pinned_reads == 2
    assert (real / "_shared" / "scripts" / "common.py").read_text() == "X = 3\n"


def test_dangling_metadata_symlink_fails_closed(layout: dict[str, Path]) -> None:
    shared = _tree(layout["shared"], "live")
    (shared / SHARED_SNAPSHOT_METADATA).symlink_to(layout["moved"])
    with pytest.raises(SkillEditValidationError):
        shared_materials_snapshot_unlocked(shared)
    assert not os.path.lexists(layout["moved"])
