from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from server.app.routes.job_view_contracts import NodeRunResponse
from server.app.routes.workspace_contracts import WorkspaceRecord


class JobBatchRequest(BaseModel):
    # Intake input fields are workflow-definition-driven (mode.input_field),
    # so extra fields pass through to the intake service verbatim.
    model_config = ConfigDict(extra="allow")

    @model_validator(mode="before")
    @classmethod
    def require_explicit_entity(cls, value: Any) -> Any:
        if isinstance(value, dict):
            entity = value.get("entity")
            if not isinstance(entity, str) or not entity.strip():
                raise ValueError(
                    "entity is required: workspace default entity fallback was retired in #1613. "
                    "Set entity explicitly to 'question', 'knowledge', or 'video' in every "
                    "/job-batches request; queued and historical replay payloads are unaffected."
                )
        return value

    entity: str
    source_kind: str
    question_ids: list[str] = Field(default_factory=list)
    knowledge_codes: list[str] = Field(default_factory=list)
    async_processing: bool = False


class JobBatchResponse(BaseModel):
    batch: dict[str, Any]
    created_count: int
    jobs: list[dict[str, Any]]


class WorkspaceCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Schema v62: the caller-provided id IS the workflow key — bound at
    # creation and immutable afterwards. No sample-template seed runs on the
    # create path anymore; demo workspaces are provisioned by
    # `make import-demo` (scripts/seed_demo.py).
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    name: str
    resource_config: dict[str, Any] = Field(default_factory=dict)


class WorkspaceUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None
    resource_config: dict[str, Any] | None = None


class WorkspaceSettingsResponse(BaseModel):
    settings: dict[str, Any]


class WorkspaceSettingsSectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflowKey: str | None = None
    nodeConfig: dict[str, dict[str, Any]] | None = None
    previewHidden: list[str] | None = None


class WorkspaceResponse(BaseModel):
    workspace: WorkspaceRecord


class WorkspacesResponse(BaseModel):
    workspaces: list[WorkspaceRecord]


class DeleteJobResponse(BaseModel):
    deleted: str


class ArtifactResponse(BaseModel):
    name: str
    content: str


class WorkspaceRunsResponse(BaseModel):
    # #410 review: typed like JobDetailResponse.runs — node-runs is the same
    # node_runs projection (path-resolved) and must carry skill_version; the
    # loose dict list let the contract drift (codex P1 on #427).
    runs: list[NodeRunResponse]


class WorkspaceDagResponse(BaseModel):
    workflow: dict[str, Any]
    nodes: list[dict[str, Any]]


class CodePoolStatus(BaseModel):
    """The single implicit code pool (P-0.5): instance-wide capacity, this
    workspace's running count, and the globally available slots."""

    capacity: int
    running: int
    available: int


class WorkspaceStatsResponse(BaseModel):
    workspace_id: str
    name: str
    workflow_label: str
    job_stats: dict[str, int]
    code_pool: CodePoolStatus
    latest_run: dict[str, Any] | None


class DeleteWorkspaceResponse(BaseModel):
    deleted: str
