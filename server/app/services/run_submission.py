"""Shared accept-time submission preparation for RunService and action preflight."""

from __future__ import annotations

from typing import Any

from server.app.services import run_batch
from server.app.services.job_errors import InvalidOperationError
from server.app.services.materials import MaterialStorageUnavailableError
from server.app.services.package_share_lifecycle import package_acceptance_fields
from server.app.services.run_expansion import RunExpansionService
from server.app.services.run_expansion_submission import (
    ITEMS_SOURCE_KIND,
    prepare_expansion_accept,
)
from server.app.services.run_item_resolution import resolve_run_items
from server.app.services.run_text_items import _prepare as prepare_text_items
from server.app.services.run_text_items import is_text_item, materialize_text_items
from server.app.workflows.shared_resources import declarations_for


def _prepare_sync(
    service: Any,
    prepared: tuple,
    *,
    workflow_key: str,
    materialize_text: bool,
    created_by: str,
) -> dict[str, Any]:
    workspace, active_revision, definition, items = prepared
    stored_items = [item for item in items if not is_text_item(item)]
    candidates = resolve_run_items(service.job_db, workspace["id"], stored_items)
    node_config, node_code_versions = service.pipeline.resolve_node_setup(
        definition, workspace, workspace["id"], workflow_key, allow_shared_resources=True
    )
    if len(stored_items) != len(items):
        start_node = definition.start_node
        text_input = start_node.text_input if start_node is not None else None
        default_filename = text_input.filename if text_input is not None else ""
        if materialize_text:
            candidates = resolve_run_items(
                service.job_db,
                workspace["id"],
                materialize_text_items(
                    service.job_db,
                    service.materials_service,
                    workspace["id"],
                    items,
                    created_by=created_by,
                    default_filename=default_filename,
                ),
            )
        else:
            if service.materials_service is None or service.materials_service.storage is None:
                raise MaterialStorageUnavailableError(
                    "Material storage is not configured on this instance "
                    "(AGENT_LEGION_S3_BUCKET is unset); text items cannot be stored"
                )
            prepare_text_items(items, default_filename)
    return {
        "revision": active_revision,
        "definition": definition,
        "candidates": candidates,
        "dedup_complete": len(stored_items) == len(items),
        "node_config": node_config,
        "node_code_versions": node_code_versions,
        "digest_payload": {
            "workflow_key": workflow_key,
            "source_kind": ITEMS_SOURCE_KIND,
            "items": items,
            "node_config": node_config,
        },
    }


def prepare_run_submission(
    service: Any,
    workspace_id: str,
    *,
    workflow_key: str,
    items: list[dict[str, Any]],
    mode: str,
    record_intake: bool,
    materialize_text: bool,
    created_by: str = "",
) -> dict[str, Any]:
    prepared = run_batch.prepare_submission(
        service,
        workspace_id,
        workflow_key,
        items,
        record_intake=record_intake,
    )
    workspace, _revision, definition, _items = prepared
    if definition.start_node.run_expansion is not None:
        expansion = prepare_expansion_accept(
            RunExpansionService(service),
            workspace_id,
            workflow_key=workflow_key,
            prepared=prepared,
        )
        declarations = declarations_for(definition)
        try:
            service.job_db.current_resource_pins(workspace_id, declarations)
            package_freeze = service.job_db.current_package_share_pins(
                workspace_id, expansion["package_inputs"]
            )
        except ValueError as exc:
            raise InvalidOperationError(str(exc)) from exc
        if not package_freeze["inputs"]:
            raise InvalidOperationError("run_expansion requires an active package-share manifest")
        return {"kind": "expansion", "prepared": prepared, "expansion": expansion}
    if mode == "async":
        materials = service.materials_service
        if any(is_text_item(item) for item in _items) and (
            materials is None or materials.storage is None
        ):
            raise MaterialStorageUnavailableError(
                "Material storage is not configured on this instance "
                "(AGENT_LEGION_S3_BUCKET is unset); text items cannot be stored"
            )
        node_config, node_code_versions = service.pipeline.resolve_node_setup(
            definition, workspace, workspace_id, workflow_key, allow_shared_resources=True
        )
        result = {
            "kind": "async",
            "prepared": prepared,
            "node_config": node_config,
            "node_code_versions": node_code_versions,
            "digest_payload": {
                "workflow_key": workflow_key,
                "source_kind": ITEMS_SOURCE_KIND,
                "items": _items,
                "node_config": node_config,
            },
        }
    else:
        result = {
            "kind": "sync",
            "prepared": prepared,
            **_prepare_sync(
                service,
                prepared,
                workflow_key=workflow_key,
                materialize_text=materialize_text,
                created_by=created_by,
            ),
        }
    declarations = declarations_for(definition)
    try:
        freeze = service.job_db.current_resource_pins(workspace_id, declarations)
    except ValueError as exc:
        raise InvalidOperationError(str(exc)) from exc
    result["resource_pins_hash"] = str(freeze["pins_hash"]) if declarations else ""
    try:
        # fmt: off
        result.update(package_acceptance_fields(service.job_db, workspace_id, _items, result["resource_pins_hash"]))
        # fmt: on
    except ValueError as exc:
        raise InvalidOperationError(str(exc)) from exc
    if result["kind"] == "sync" and result["dedup_complete"]:
        result["fresh_candidates"] = service.pipeline.collect_fresh_candidates(
            workspace_id, result["candidates"], result["job_namespace_hash"]
        )
    else:
        result["fresh_candidates"] = None
    return result
