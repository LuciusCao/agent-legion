"""Allowlisted DTOs for the explicit cross-workspace studio-agent read surface."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from server.app.routes.studio_agent_job_tool_contracts import (
    StudioAgentJobNode,
    StudioAgentJobRun,
    StudioAgentJobView,
)
from server.app.routes.studio_agent_tool_contracts import StudioAgentActiveWorkflowResponse
from server.app.routes.workflow_node_code_contracts import WorkflowNodeCodeResponse


class StudioAgentAccessibleWorkspace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    effective_role: Literal["viewer", "editor", "admin"]


class StudioAgentAccessibleWorkspacesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    home_workspace_id: str | None
    workspaces: list[StudioAgentAccessibleWorkspace]


class StudioAgentTargetActiveWorkflowResponse(StudioAgentActiveWorkflowResponse):
    model_config = ConfigDict(extra="forbid")


class StudioAgentTargetNodeCodeResponse(WorkflowNodeCodeResponse):
    model_config = ConfigDict(extra="forbid")


class StudioAgentTargetJobDetail(BaseModel):
    """Target reads omit the home diagnosis surface's suggested action cards."""

    model_config = ConfigDict(extra="forbid")

    job: StudioAgentJobView
    nodes: list[StudioAgentJobNode]
    runs: list[StudioAgentJobRun]
    artifacts: list[str]
