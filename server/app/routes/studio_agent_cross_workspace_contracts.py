"""Allowlisted DTOs for the explicit cross-workspace studio-agent read surface."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

import server.app.routes.workflow_contracts as workflow_contracts
from server.app.routes.studio_agent_job_tool_contracts import (
    StudioAgentJobNode,
    StudioAgentJobRun,
    StudioAgentJobView,
)
from server.app.routes.workflow_node_code_contracts import WorkflowNodeCodeResponse
from server.app.routes.workflow_revisions_contracts import WorkflowRevisionSummary


class StudioAgentAccessibleWorkspace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    effective_role: Literal["viewer", "editor", "admin"]


class StudioAgentAccessibleWorkspacesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    home_workspace_id: str | None
    workspaces: list[StudioAgentAccessibleWorkspace]


class StudioAgentTargetActiveWorkflowResponse(BaseModel):
    """Target active workflow without the home authoring YAML or workflow key."""

    model_config = ConfigDict(extra="forbid")

    state: Literal["active", "empty"]
    revision: WorkflowRevisionSummary | None = None
    workflow: workflow_contracts.WorkflowDefinitionResponse | None = None


class StudioAgentTargetNodeCodeResponse(WorkflowNodeCodeResponse):
    model_config = ConfigDict(extra="forbid")


class StudioAgentTargetJobDetail(BaseModel):
    """Target reads omit the home diagnosis surface's suggested action cards."""

    model_config = ConfigDict(extra="forbid")

    job: StudioAgentJobView
    nodes: list[StudioAgentJobNode]
    runs: list[StudioAgentJobRun]
    artifacts: list[str]
