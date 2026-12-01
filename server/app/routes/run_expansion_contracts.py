"""Read-only run expansion preview and generic lineage contracts (#1565)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from server.app.routes.workflow_node_contracts import WorkflowRunExpansionResponse


class RunExpansionRuntimeNodeResponse(BaseModel):
    key: str
    label: str
    config_schema: dict[str, Any]


class RunExpansionRuntimeResponse(BaseModel):
    run_expansion: WorkflowRunExpansionResponse | None = None
    node: RunExpansionRuntimeNodeResponse | None = None


class RunExpansionItemRecord(BaseModel):
    position: int = Field(ge=0)
    source_job_id: str
    bundle_id: str
    params: dict[str, Any]
    title: str


class RunExpansionItemsResponse(BaseModel):
    items: list[RunExpansionItemRecord]
    total: int = Field(ge=0)
    next_cursor: int | None = Field(default=None, ge=0)
    planning_content_hash: str


class RunItemSourceRecord(BaseModel):
    source_workspace_id: str
    source_package_id: int
    source_package_item_id: str
    source_job_id: str
    source_workflow_revision_id: str
    source_node_key: str
    source_artifact_name: str
    source_artifact_version: str
    source_content_hash: str
    target_bundle_id: str
    target_material_id: str
    target_content_hash: str
    created_at: str | None = None


class JobInputSourcesResponse(BaseModel):
    job_id: str
    run_id: str
    item_index: int | None = None
    params: dict[str, Any]
    sources: list[RunItemSourceRecord] = Field(default_factory=list)
