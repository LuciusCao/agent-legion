from __future__ import annotations

from pydantic import BaseModel, Field

from server.app.routes.package_contracts import WorkspacePackageResultResponse
from server.app.routes.package_history_contracts import WorkspacePackageItemResponse


class ReleasePackageRecord(WorkspacePackageItemResponse):
    kind: str = "legacy"
    status: str = "legacy"
    created_by: str = ""
    updated_at: str | None = None
    finished_at: str | None = None
    release_manifest_revision: int | None = None
    release_manifest_hash: str | None = None
    package_manifest_hash: str | None = None
    succeeded_count: int | None = None
    failed_count: int | None = None
    retry_of_package_id: int | None = None
    error_message: str = ""
    shareable: bool = False
    package_id: int | None = None
    package_status: str | None = None
    package_filename: str | None = None
    download_url: str | None = None


class ReleasePackageJobResponse(WorkspacePackageResultResponse):
    seq: int = Field(ge=0)
    workflow_revision_id: str
    workflow_definition_hash: str


class ReleasePackageJobsResponse(BaseModel):
    jobs: list[ReleasePackageJobResponse]
    next_cursor: str | None = None


class ReleasePackageItemRecord(BaseModel):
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


class ReleasePackageItemsResponse(BaseModel):
    items: list[ReleasePackageItemRecord]
    next_cursor: str | None = None
