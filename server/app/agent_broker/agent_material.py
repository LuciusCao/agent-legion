"""Claim identity and protocol admission for one velites Agent material."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from server.app.agent_broker.agent_artifacts import stage_agent_inputs
from server.app.agent_broker.agent_material_host import freeze_agent_material
from server.app.executors.models import ExecutionContext
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.material_claim_descriptors import material_claim_block
from server.app.workflows.agent_material import MATERIAL_DOWNLOAD_KEY, MATERIAL_MANIFEST_KEY
from server.app.workflows.schema import WorkflowNode
from shared.material_cache import MATERIALS_CACHE_DIRNAME, MaterializeError
from shared.protocol import AGENT_MATERIAL_PROTOCOL_VERSION

__all__ = ["freeze_agent_material"]

_IDENTITY_FIELDS = (
    "material_id",
    "filename",
    "content_type",
    "size_bytes",
    "content_hash",
    "upload_generation",
)


def stage_agent_dispatch_inputs(
    artifact_store: Any, context: ExecutionContext, manifest: dict[str, Any]
) -> None:
    node = WorkflowNode(
        key=context.node_key,
        label=context.node_key,
        capability="",
        material=bool(context.runtime.get("material")),
    )
    node_execution = context.runtime["node_execution"]
    runtime = (
        str(node_execution.get("runtime") or "") if isinstance(node_execution, Mapping) else ""
    )
    freeze_agent_material(
        manifest,
        node=node,
        runtime=runtime,
        workspace_id=context.workspace_id,
        job=context.job,
        connect_source=artifact_store.connect_source,
        cache_root=context.job_dir.parent.parent / MATERIALS_CACHE_DIRNAME,
        storage=getattr(artifact_store, "material_storage", None),
    )
    return stage_agent_inputs(artifact_store, context, manifest)


def agent_material_admission_reason(
    manifest: Mapping[str, Any], worker_protocol_version: int
) -> str | None:
    if (
        MATERIAL_MANIFEST_KEY in manifest
        and worker_protocol_version < AGENT_MATERIAL_PROTOCOL_VERSION
    ):
        return "agent_material_protocol_too_old"
    return None


def reject_agent_material(manifest: Mapping[str, Any], protocol: int, state: Any) -> bool:
    reason = agent_material_admission_reason(manifest, protocol)
    if reason is not None:
        state.skip_reasons[reason] += 1
    return reason is not None


def _declaration(manifest: Mapping[str, Any]) -> Mapping[str, Any]:
    value = manifest.get(MATERIAL_MANIFEST_KEY)
    if not isinstance(value, Mapping):
        raise MaterializeError("Agent material declaration is missing or malformed")
    try:
        if int(value["version"]) != 1:
            raise ValueError("unsupported version")
        if len(str(value["sha256"])) != 64:
            raise ValueError("invalid sha256")
        int(value["sha256"], 16)
        for key in _IDENTITY_FIELDS:
            value[key]
    except (KeyError, TypeError, ValueError) as exc:
        raise MaterializeError("Agent material declaration is missing or malformed") from exc
    return value


def inject_agent_material_claim(
    object_store: JobArtifactObjectStore | None,
    manifest: dict[str, Any],
    *,
    worker_protocol_version: int,
) -> None:
    """Attach a claim-time presigned descriptor after identity/authorization checks."""
    if MATERIAL_MANIFEST_KEY not in manifest:
        return
    if worker_protocol_version < AGENT_MATERIAL_PROTOCOL_VERSION:
        raise MaterializeError(
            f"Agent material input requires Worker protocol v{AGENT_MATERIAL_PROTOCOL_VERSION}+"
        )
    declared = _declaration(manifest)
    if object_store is None:
        raise MaterializeError("Agent material claim requires the job database")
    job = {
        "input_json": {
            "type": "material",
            "material_id": str(declared["material_id"]),
        }
    }
    descriptor = material_claim_block(
        object_store.database_dsn,
        str(manifest.get("workspace_id") or ""),
        job,
        storage=object_store.storage,
        worker_protocol_version=worker_protocol_version,
    )
    if descriptor is None:
        raise MaterializeError("Agent material claim did not resolve to a material")
    for key in _IDENTITY_FIELDS:
        if descriptor[key] != declared[key]:
            raise MaterializeError(
                f"Agent material identity changed after dispatch ({key}); refusing to execute"
            )
    manifest[MATERIAL_DOWNLOAD_KEY] = descriptor
