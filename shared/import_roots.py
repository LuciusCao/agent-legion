"""Top-level Python modules and packages exposed by an import root."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from shared.code_contract import CODE_BUNDLE_LIBS_DIR, CODE_BUNDLE_NODE_FILE


def execution_entrypoint_module_names() -> frozenset[str]:
    return frozenset(
        {
            PurePosixPath(CODE_BUNDLE_LIBS_DIR).parts[0],
            PurePosixPath(CODE_BUNDLE_NODE_FILE).stem,
            "__main__",
            "_code_node_custom",
        }
    )


def import_root_module_names(import_root: Path) -> frozenset[str]:
    names: set[str] = set()
    try:
        entries = list(import_root.iterdir())
    except OSError:
        return frozenset()
    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.is_file() and entry.suffix == ".py" and entry.stem.isidentifier():
            names.add(entry.stem)
        elif entry.is_dir() and entry.name.isidentifier():
            names.add(entry.name)
    return frozenset(names)
