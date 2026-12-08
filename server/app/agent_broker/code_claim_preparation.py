"""Resolve published code and prove its exact-input Worker eligibility."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from server.app.agent_broker.code_eligibility import is_node_worker_eligible
from server.app.services.node_code_pins import frozen_dispatch_pin
from server.app.services.node_code_resolution import resolve_dispatch_node_code


def resolve_eligible_code_text(
    worker: Any,
    workspace_id: str,
    workflow_key: str,
    job: Mapping[str, Any],
    node: Any,
    run_payload: dict[str, Any] | None,
) -> str | None:
    code_text = resolve_dispatch_node_code(
        worker.job_db,
        worker.settings.executor_runtime.workflows.custom_nodes_enabled,
        workspace_id,
        workflow_key,
        node.key,
        frozen_dispatch_pin(job.get("node_code_pins"), run_payload, node.key),
    )
    if code_text is None:
        return None
    eligible = is_node_worker_eligible(
        code_text, Path(worker.settings.root_dir), worker.job_db, job, node
    )
    return code_text if eligible else None
