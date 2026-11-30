"""Side-effect-free run submission preflight for Studio Agent action requests."""

from __future__ import annotations

from typing import Any

from server.app.services import run_batch
from server.app.services.job_errors import InvalidOperationError
from server.app.services.materials import MaterialStorageUnavailableError
from server.app.services.run_expansion import RunExpansionService
from server.app.services.run_expansion_share import load_share_context
from server.app.services.run_item_resolution import resolve_run_items
from server.app.services.run_text_items import _prepare as prepare_text_items
from server.app.services.run_text_items import is_text_item
from server.app.workflows.shared_resources import declarations_for


def preflight_run_submission(run_service: Any, target: str, action: dict[str, Any]) -> None:
    workspace, _revision, definition, items = run_batch.prepare_submission(
        run_service, target, target, list(action["items"])
    )
    start = definition.start_node
    expansion = start.run_expansion if start is not None else None
    if expansion is not None:
        if len(items) != 1 or items[0].get("type") != "material":
            raise InvalidOperationError(
                "run_expansion requires exactly one package-share manifest material"
            )
        expansion_service = RunExpansionService(run_service)
        if not expansion_service.enabled:
            raise MaterialStorageUnavailableError(
                "run_expansion requires configured material object storage"
            )
        expansion_service.pipeline.resolve_node_setup(
            definition, workspace, target, target, allow_shared_resources=True
        )
        load_share_context(
            run_service.materials_service,
            expansion_service.sources,
            target,
            str(items[0].get("material_id") or ""),
        )
    elif action.get("mode") == "async":
        materials = run_service.materials_service
        if any(is_text_item(item) for item in items) and (
            materials is None or materials.storage is None
        ):
            raise MaterialStorageUnavailableError(
                "Material storage is not configured on this instance "
                "(AGENT_LEGION_S3_BUCKET is unset); text items cannot be stored"
            )
        run_service.pipeline.resolve_node_setup(
            definition, workspace, target, target, allow_shared_resources=True
        )
    else:
        stored_items = [item for item in items if not is_text_item(item)]
        resolve_run_items(run_service.job_db, target, stored_items)
        run_service.pipeline.resolve_node_setup(
            definition, workspace, target, target, allow_shared_resources=True
        )
        if len(stored_items) != len(items):
            materials = run_service.materials_service
            if materials is None or materials.storage is None:
                raise MaterialStorageUnavailableError(
                    "Material storage is not configured on this instance "
                    "(AGENT_LEGION_S3_BUCKET is unset); text items cannot be stored"
                )
            text_input = start.text_input if start is not None else None
            prepare_text_items(items, text_input.filename if text_input is not None else "")
    try:
        run_service.job_db.validate_current_resource_pins(target, declarations_for(definition))
    except ValueError as exc:
        raise InvalidOperationError(str(exc)) from exc
