"""One-shot immutable local input views for memoized code execution."""

from __future__ import annotations

import hashlib
import logging
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

from server.app.executors.models import ExecutionContext, ExecutionResult
from server.app.services.node_memo import memo_node_from_job, quality_replay_pins
from server.app.services.node_memo_support import memo_support
from server.app.services.node_memo_support_connection import invalid_public_connection_fields
from server.app.workflows.validation_view import safe_relative

logger = logging.getLogger(__name__)
_CHUNK = 1024 * 1024


class LocalMemoExecution:
    def __init__(
        self,
        context: ExecutionContext,
        original_job_dir: Path,
        directory: tempfile.TemporaryDirectory[str],
        input_refs: tuple[tuple[str, str], ...],
    ) -> None:
        self.context = context
        self.original_job_dir = original_job_dir
        self.directory = directory
        self.input_refs = input_refs

    def attach(self, result: ExecutionResult) -> ExecutionResult:
        moves: tuple[tuple[str, str], ...] = ()
        if result.status == "completed":
            root = Path(self.directory.name)
            moves = tuple(
                (str(self.original_job_dir / name), str(root / name))
                for name in self.context.expected_outputs
                if (root / name).is_file()
            )
        return replace(
            result,
            node_memo_input_refs=self.input_refs,
            staged_file_moves=(*result.staged_file_moves, *moves),
        )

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


def prepare_local_memo_execution(
    context: ExecutionContext, job_db: Any
) -> LocalMemoExecution | None:
    """Copy/hash each input once and execute against only that immutable view.

    Unsupported or replay executions retain the legacy path. A staging failure
    disables memo metadata and also retains the legacy path, so execution keeps
    its existing success/failure semantics without risking a false fingerprint.
    """
    if job_db is None or context.node_code is None:
        return None
    node = memo_node_from_job(context.job, str(context.node_key))
    if node is None:
        return None
    try:
        run_id = str(context.job.get("run_id") or "")
        if run_id:
            run = job_db.get_run(run_id)
            if run is None or quality_replay_pins(run.get("frozen_pins_json")):
                return None
        connection_key = str(context.node_config.get("connection") or "")
        if not connection_key:
            properties = node.config_schema.get("properties") or {}
            connection_property = properties.get("connection") or {}
            connection_key = str(connection_property.get("default") or "")
        if not memo_support(
            node,
            context.node_code,
            connection_key=connection_key,
            connection_identity_complete=isinstance(
                context.node_config.get("connection_config"), dict
            ),
            invalid_public_fields=invalid_public_connection_fields(
                context.node_config.get("connection_config") or {}
            ),
        ).supported:
            return None
        context.job_dir.mkdir(parents=True, exist_ok=True)
        directory = tempfile.TemporaryDirectory(prefix=".memo-inputs-", dir=context.job_dir)
    except Exception:
        # #204 broad-except audit: optional memo preparation covers DB and
        # filesystem failures. The legacy executor remains authoritative;
        # without a complete immutable view there is simply no store.
        logger.warning("local memo execution view unavailable", exc_info=True)
        return None
    try:
        refs: dict[str, str] = {}
        root = Path(directory.name)
        for raw_name in context.inputs:
            name = safe_relative(str(raw_name))
            if name is None or name in refs:
                continue
            digest = _copy_and_hash(context.job_dir / name, root / name)
            refs[name] = f"sha256:{digest}"
        staged_context = replace(context, job_dir=root)
        return LocalMemoExecution(
            staged_context, context.job_dir, directory, tuple(sorted(refs.items()))
        )
    except Exception:
        # #204 broad-except audit: copy/hash is the optional memo boundary;
        # any source or staging I/O error discards the partial private view and
        # executes through the legacy path without memo metadata.
        directory.cleanup()
        logger.warning("local memo input staging failed", exc_info=True)
        return None
