"""Strict Studio Agent action-request and target-release transport contracts."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from server.app.routes.release_package_contracts import WorkspacePackageResultResponse
from server.app.routes.run_contracts import RunCreateRequest
from server.app.routes.run_expansion_contracts import (
    JobInputSourcesResponse,
    RunExpansionItemsResponse,
)
from server.app.routes.studio_agent_authoring_action_contracts import (
    StudioAgentAuthoringAction,
    StudioAgentAuthoringActionResult,
)
from server.app.routes.workspace_release_manifest_contracts import (
    WorkspaceReleaseManifestHistoryResponse,
    WorkspaceReleaseManifestRecord,
)

_SHA256 = r"^[0-9a-f]{64}$"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StudioAgentReleaseManifestUpdateAction(_StrictModel):
    kind: Literal["release_manifest_update"]
    artifact_names: list[str]
    expected_revision: int = Field(ge=0)
    expected_manifest_hash: str = Field(pattern=_SHA256)


class StudioAgentActionJobFilter(_StrictModel):
    status: str | None = None
    search: str | None = None
    workflow_version: int | None = None
    workflow_version_none: bool = False
    active_node_key: str | None = None
    packed: int | None = None
    paused: bool | None = None

    def to_filter(self):
        from server.app.jobs.queries.job_filtering import JobListFilter

        return JobListFilter(**self.model_dump())


class StudioAgentReleasePackageCreateAction(_StrictModel):
    kind: Literal["release_package_create"]
    job_ids: list[str] | None = None
    filter: StudioAgentActionJobFilter | None = None
    exclude_ids: list[str] = Field(default_factory=list)
    expected_release_manifest_revision: int = Field(ge=0)
    expected_release_manifest_hash: str = Field(pattern=_SHA256)

    @model_validator(mode="after")
    def check_job_selection(self) -> Self:
        if (self.job_ids is None) == (self.filter is None):
            raise ValueError("Provide exactly one of job_ids or filter")
        return self

    def resolved_filter(self):
        return self.filter.to_filter() if self.filter is not None else None


class StudioAgentPackageShareCreateAction(_StrictModel):
    kind: Literal["package_share_create"]
    source_workspace_id: str = Field(min_length=1, max_length=64)
    source_package_id: int = Field(ge=1)
    expected_package_manifest_hash: str = Field(pattern=_SHA256)


class StudioAgentNodeCodePublishAction(_StrictModel):
    kind: Literal["node_code_publish"]
    node_key: str = Field(min_length=1)
    expected_draft_hash: str = Field(pattern=_SHA256)
    expected_capability: str


class StudioAgentRunCreateAction(RunCreateRequest):
    kind: Literal["run_create"]


class StudioAgentRunExpansionResumeAction(_StrictModel):
    kind: Literal["run_expansion_resume"]
    run_id: str = Field(min_length=1, max_length=128)
    planning_content_hash: str = Field(pattern=_SHA256)
    items_total: int = Field(ge=1)


StudioAgentAction = Annotated[
    StudioAgentReleaseManifestUpdateAction
    | StudioAgentReleasePackageCreateAction
    | StudioAgentPackageShareCreateAction
    | StudioAgentNodeCodePublishAction
    | StudioAgentRunCreateAction
    | StudioAgentRunExpansionResumeAction
    | StudioAgentAuthoringAction,
    Field(discriminator="kind"),
]


class StudioAgentActionRequestCreate(_StrictModel):
    action: StudioAgentAction
    idempotency_key: str = Field(min_length=1, max_length=200)
    ttl_seconds: int = Field(default=3600, ge=60, le=86400)


class StudioAgentActionRequestConfirm(_StrictModel):
    expected_payload_hash: str = Field(pattern=_SHA256)
    expected_version: int = Field(ge=1)
    confirmation_key: str = Field(min_length=1, max_length=200)


class StudioAgentActionRequestCancel(_StrictModel):
    expected_payload_hash: str = Field(pattern=_SHA256)
    expected_version: int = Field(ge=1)


class StudioAgentActionResult(StudioAgentAuthoringActionResult):
    manifest_revision: int | None = Field(default=None, ge=0)
    manifest_hash: str | None = Field(default=None, pattern=_SHA256)
    package_id: int | None = Field(default=None, ge=1)
    package_status: str | None = None
    package_manifest_hash: str | None = Field(default=None, pattern=_SHA256)
    operation_id: str | None = None
    share_id: str | None = None
    share_status: str | None = None
    manifest_material_id: str | None = None
    run_id: str | None = None
    run_status: str | None = None
    batch_status: str | None = None
    items_total: int | None = Field(default=None, ge=0)


class StudioAgentActionRequestRecord(_StrictModel):
    id: str
    target_workspace_id: str
    action: StudioAgentAction
    status: Literal["pending", "confirming", "confirmed", "cancelled", "expired"]
    version: int = Field(ge=1)
    requested_by: str
    confirmed_by: str | None = None
    payload_hash: str = Field(pattern=_SHA256)
    result: StudioAgentActionResult | None = None
    confirmation_key: str | None = None
    created_at: str | None = None
    expires_at: str
    resolved_at: str | None = None


class StudioAgentActionRequestResponse(_StrictModel):
    request: StudioAgentActionRequestRecord


class StudioAgentReleaseManifestRecord(WorkspaceReleaseManifestRecord):
    model_config = ConfigDict(extra="forbid")


class StudioAgentReleaseManifestHistoryResponse(WorkspaceReleaseManifestHistoryResponse):
    model_config = ConfigDict(extra="forbid")


class StudioAgentReleasePackageRecord(_StrictModel):
    id: int
    workspace_id: str
    name: str
    kind: str
    status: str
    video_count: int
    size_bytes: int
    created_at: str | None = None
    updated_at: str | None = None
    finished_at: str | None = None
    created_by: str
    release_manifest_revision: int | None = None
    release_manifest_hash: str | None = None
    package_manifest_hash: str | None = None
    succeeded_count: int | None = None
    failed_count: int | None = None
    error_message: str = ""
    shareable: bool = False


class StudioAgentReleasePackagesResponse(_StrictModel):
    packages: list[StudioAgentReleasePackageRecord]


class StudioAgentReleasePackageJobRecord(WorkspacePackageResultResponse):
    model_config = ConfigDict(extra="forbid")

    seq: int = Field(ge=0)
    workflow_revision_id: str
    workflow_definition_hash: str


class StudioAgentReleasePackageJobsResponse(_StrictModel):
    jobs: list[StudioAgentReleasePackageJobRecord]
    next_cursor: str | None = None


class StudioAgentReleasePackageItemRecord(_StrictModel):
    id: str
    seq: int
    package_id: int
    job_id: str
    workflow_revision_id: str
    node_key: str
    artifact_name: str
    artifact_version: str
    entry_path: str
    content_hash: str
    size_bytes: int | None = None
    status: str
    reason_code: str | None = None
    message: str | None = None


class StudioAgentReleasePackageItemsResponse(_StrictModel):
    items: list[StudioAgentReleasePackageItemRecord]
    next_cursor: str | None = None


class StudioAgentRunExpansionItemsResponse(RunExpansionItemsResponse):
    model_config = ConfigDict(extra="forbid")


class StudioAgentJobInputSourcesResponse(JobInputSourcesResponse):
    model_config = ConfigDict(extra="forbid")
