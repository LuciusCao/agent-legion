from __future__ import annotations

from pathlib import Path
from typing import Any

from server.app.jobs import JobQueries
from server.app.services.workflow_definitions import workspace_active_definition
from server.app.services.workspace_package_contracts import WorkspacePackageNotReadyError


def workspace_artifact_names(
    job_db: JobQueries, workspace_id: str, workflow_keys: set[str], base_names: set[str]
) -> list[str]:
    """Return the curated artifact list for packaging.

    Every workflow goes through the generic path: ``base_names`` merged with
    the declared node outputs from the workspace's active workflow revision
    (schema v50).
    """
    names = set(base_names)
    for workflow_key in workflow_keys:
        if not workflow_key:
            continue
        definition = workspace_active_definition(job_db, workspace_id, workflow_key)
        if definition is None:
            continue
        for node in definition.nodes.values():
            names.update(node.outputs)
    return sorted(names)


def resolve_immutable_download(
    service: Any,
    workspace_id: str,
    package_id: int,
    package: dict[str, Any],
    package_path: Path | None,
) -> tuple[dict[str, Any], Path]:
    with service.builder.package_lock(workspace_id, package_id):
        package = service.records.reconcile(package)
        if package["status"] not in {"ready", "ready_with_failures"}:
            raise WorkspacePackageNotReadyError("Package is not ready for download")
        if package_path is not None and package_path.exists():
            return package, package_path
        return package, service.builder.rebuild_download(workspace_id, package_id)
