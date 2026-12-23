"""Read-only expansion acceptance preparation shared by service and action preflight."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from server.app.services.job_errors import InvalidOperationError
from server.app.services.materials import MaterialStorageUnavailableError
from server.app.services.package_shares.identity import canonical_run_item_id
from server.app.services.run_expansion_share import load_share_context

ITEMS_SOURCE_KIND = "items"


def prepare_expansion_accept(
    service: Any,
    workspace_id: str,
    *,
    workflow_key: str,
    prepared: tuple,
) -> dict[str, Any]:
    workspace, active_revision, definition, items = prepared
    start = definition.start_node
    expansion = start.run_expansion if start is not None else None
    if expansion is None:
        raise InvalidOperationError("Workflow does not declare run_expansion")
    if len(items) != 1 or items[0].get("type") != "material":
        raise InvalidOperationError(
            "run_expansion requires exactly one package-share manifest material"
        )
    if not service.enabled:
        raise MaterialStorageUnavailableError(
            "run_expansion requires configured material object storage"
        )
    node_config, node_code_versions = service.pipeline.resolve_node_setup(
        definition, workspace, workspace_id, workflow_key, allow_shared_resources=True
    )
    context = load_share_context(
        service.materials_service,
        service.sources,
        workspace_id,
        canonical_run_item_id(items[0], "material"),
    )
    return {
        "revision": active_revision,
        "definition": definition,
        "items": items,
        "expansion": expansion,
        "node_config": node_config,
        "node_code_versions": node_code_versions,
        "context": context,
        "package_inputs": [
            {"type": "material", "id": str(context["material"]["id"])},
            *[
                {"type": "material", "id": str(row["target_material_id"])}
                for row in context["artifacts"]
            ],
            *[
                {"type": "bundle", "id": str(bundle_id)}
                for bundle_id in context["bundles"].values()
            ],
        ],
        "digest_payload": {
            "workflow_key": workflow_key,
            "source_kind": ITEMS_SOURCE_KIND,
            "items": items,
            "node_config": node_config,
            "run_expansion": asdict(expansion),
        },
    }
