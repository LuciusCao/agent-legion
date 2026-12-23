"""RunService-facing shared-resource accept helper."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from server.app.jobs.queries import package_share_run_pins as package_pins
from server.app.services.job_errors import InvalidOperationError
from server.app.workflows.shared_resources import (
    declarations_for,
    resource_freeze_from_run,
    resource_pins_hash,
)


def require_run_api_for_shared_resources(definition: Any, allowed: bool) -> None:
    if declarations_for(definition) and not allowed:
        raise InvalidOperationError(
            "Shared resources require the /runs API; legacy /job-batches is not supported"
        )


def accept_resource_run(
    job_db: Any,
    *,
    workspace_id: str,
    workflow_key: str,
    source_kind: str,
    digest_payload: dict[str, Any],
    status: str,
    node_code_versions: dict[str, Any],
    declarations: Mapping[str, list[str]],
    package_inputs: Iterable[Mapping[str, Any]] = (),
    created_by: str = "",
) -> tuple[dict[str, Any], bool, str, bool] | None:
    """Resolve declarations and every supplied candidate in one accept transaction.

    Empty candidates alone select the legacy no-package path. Nonempty candidates
    must remain present even when an advisory prequery resolved no active Shares.
    """
    package_inputs = tuple(package_inputs)
    if not declarations and not package_inputs:
        return None
    try:
        run, created, was_failed = job_db.create_resource_run(
            workflow_key,
            source_kind,
            digest_payload,
            workspace_id=workspace_id,
            status=status,
            frozen_pins={"node_code_versions": node_code_versions},
            declarations=declarations,
            package_inputs=package_inputs,
            created_by=created_by,
        )
    except ValueError as exc:
        raise InvalidOperationError(str(exc)) from exc
    shared_hash = resource_pins_hash(resource_freeze_from_run(run))
    package_hash = str(package_pins.package_share_freeze_from_run(run)["pins_hash"])
    return run, created, package_pins.execution_job_namespace(shared_hash, package_hash), was_failed


def accept_items_run(
    job_db: Any,
    *,
    definition: Any,
    workspace_id: str,
    workflow_key: str,
    source_kind: str,
    digest_payload: dict[str, Any],
    status: str,
    node_code_versions: dict[str, Any],
    package_inputs: Iterable[Mapping[str, Any]] = (),
) -> tuple[dict[str, Any], str]:
    accepted = accept_resource_run(
        job_db,
        workspace_id=workspace_id,
        workflow_key=workflow_key,
        source_kind=source_kind,
        digest_payload=digest_payload,
        status=status,
        node_code_versions=node_code_versions,
        declarations=declarations_for(definition),
        package_inputs=package_inputs,
    )
    if accepted is not None:
        return accepted[0], accepted[2]
    run = job_db.create_run(
        workflow_key,
        source_kind,
        digest_payload,
        workspace_id=workspace_id,
        status=status,
        frozen_pins={"node_code_versions": node_code_versions},
    )
    return run, ""
