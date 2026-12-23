"""Accept or rejoin an expansion run with its complete execution-input freeze."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from server.app.jobs.queries.package_share_run_pins import execution_pin_fields
from server.app.services.job_errors import InvalidOperationError
from server.app.services.run_expansion_share import share_context_spec
from server.app.workflows.shared_resource_run import accept_items_run
from server.app.workflows.shared_resources import declarations_for


def accept_expansion_batch(
    service: Any,
    workspace_id: str,
    *,
    workflow_key: str,
    created_by: str,
    preparation: dict[str, Any],
    accept_run: Any = accept_items_run,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    active_revision = preparation["revision"]
    definition = preparation["definition"]
    digest_payload = preparation["digest_payload"]
    package_inputs = preparation["package_inputs"]
    try:
        run_id = service.batch_queries.accepted_run_id(
            workspace_id,
            workflow_key,
            "items",
            digest_payload,
            declarations_for(definition),
            package_inputs,
        )
    except ValueError as exc:
        raise InvalidOperationError(str(exc)) from exc
    batch = service.job_db.get_run_batch(run_id)
    if batch is not None:
        return service.job_db.get_run(run_id), batch, str(batch["planning_run_id"])

    run, pins_hash = accept_run(
        service.job_db,
        definition=definition,
        workspace_id=workspace_id,
        workflow_key=workflow_key,
        source_kind="items",
        digest_payload=digest_payload,
        status="created",
        node_code_versions=preparation["node_code_versions"],
        package_inputs=package_inputs,
    )
    planning_run = service.batch_queries.accept_planning_run(
        run, workspace_id=workspace_id, workflow_key=workflow_key
    )
    run_id = str(run["id"])
    planning_run_id = str(planning_run["id"])
    spec = {
        "phase": "planning",
        "items": preparation["items"],
        "workflow_revision_id": str(active_revision["id"]),
        "node_config": preparation["node_config"],
        "node_code_versions": preparation["node_code_versions"],
        **execution_pin_fields(run, pins_hash),
        "run_expansion": asdict(preparation["expansion"]),
        "share": share_context_spec(preparation["context"]),
        "planning_attempt": 1,
    }
    service.job_db.create_run_batch(
        run_id,
        workspace_id,
        spec,
        0,
        created_by,
        status="planning",
        planning_run_id=planning_run_id,
    )
    batch = service.job_db.get_run_batch(run_id)
    if batch is None:
        raise RuntimeError("run expansion accept did not return its batch")
    return run, batch, planning_run_id
