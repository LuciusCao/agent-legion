from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from server.app.routes.job_batch_filter_contracts import JobSelectionMixin


class WorkspacePackageRequest(JobSelectionMixin):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: str | None = Field(default=None, max_length=256)
    expected_release_manifest_revision: int | None = Field(default=None, ge=0)
    expected_release_manifest_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class WorkspacePackageRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: str | None = Field(default=None, max_length=256)


class WorkspacePackageResultResponse(BaseModel):
    job_id: str
    status: Literal["succeeded", "failed"]
    reason_code: str | None = None
    message: str | None = None


class WorkspacePackageResponse(BaseModel):
    results: list[WorkspacePackageResultResponse]
    succeeded_count: int
    failed_count: int
    package_id: int | None = None
    package_status: str | None = None
    package_manifest_hash: str | None = None
    package_filename: str | None = None
    download_url: str | None = None


class WorkspacePackageStatusResetResponse(BaseModel):
    results: list[WorkspacePackageResultResponse]
    succeeded_count: int
    failed_count: int
