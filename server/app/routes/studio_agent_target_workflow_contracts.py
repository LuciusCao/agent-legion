"""Allowlisted active-workflow DTOs for explicit target-workspace reads (#1636)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from server.app.routes.workflow_contracts import WorkflowEdgeResponse, WorkflowIntakeResponse
from server.app.routes.workflow_node_contracts import WorkflowNodeResponse
from server.app.routes.workflow_revisions_contracts import WorkflowRevisionSummary


class StudioAgentTargetWorkflowNodeResponse(WorkflowNodeResponse):
    config: dict[str, Any] = Field(default_factory=dict)
    config_schema: dict[str, Any] = Field(default_factory=dict)


class StudioAgentTargetWorkflowDefinitionResponse(BaseModel):
    key: str
    label: str
    intake: WorkflowIntakeResponse
    nodes: list[StudioAgentTargetWorkflowNodeResponse]
    edges: list[WorkflowEdgeResponse]


class StudioAgentTargetActiveWorkflowResponse(BaseModel):
    """Published target content with vault values and reference names masked."""

    model_config = ConfigDict(extra="forbid")

    state: Literal["active", "empty"]
    revision: WorkflowRevisionSummary | None = None
    workflow: StudioAgentTargetWorkflowDefinitionResponse | None = None
    definition_yaml: str | None = None
