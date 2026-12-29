"""Short-lived immutable input copies used to fingerprint before dispatch."""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from server.app.workflows.validation_view import safe_relative

_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class StagedNodeMemoInputs:
    directory: tempfile.TemporaryDirectory[str]
    refs: tuple[tuple[str, str], ...]

    def close(self) -> None:
        self.directory.cleanup()


def _copy_and_hash(source: Path, target: Path) -> str:
    digest = hashlib.sha256()
    target.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as reader, target.open("xb") as writer:
        while chunk := reader.read(_CHUNK):
            digest.update(chunk)
            writer.write(chunk)
    return digest.hexdigest()


def stage_node_memo_inputs(job_dir: Path, inputs: Iterable[str]) -> StagedNodeMemoInputs:
    job_dir.mkdir(parents=True, exist_ok=True)
    directory = tempfile.TemporaryDirectory(prefix=".memo-lookup-", dir=job_dir)
    try:
        root = Path(directory.name)
        refs: dict[str, str] = {}
        for raw_name in inputs:
            name = safe_relative(str(raw_name))
            if name is None or name in refs:
                continue
            digest = _copy_and_hash(job_dir / name, root / name)
            refs[name] = f"sha256:{digest}"
        return StagedNodeMemoInputs(directory, tuple(sorted(refs.items())))
    except BaseException:
        # #204 broad-except audit: temporary input copies must be removed even
        # for process-control exceptions; the original exception is re-raised
        # unchanged after cleanup and no lookup/execution decision is hidden.
        directory.cleanup()
        raise
