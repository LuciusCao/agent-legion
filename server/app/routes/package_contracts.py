from __future__ import annotations

from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, WithJsonSchema

from server.app.routes.job_batch_filter_contracts import JobSelectionMixin
from server.app.services.package_identity import PackageNameValidationError, normalize_package_name


def _validated_package_name(value: str) -> str:
    try:
        return str(normalize_package_name(value))
    except PackageNameValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


PackageName = Annotated[
    str,
    AfterValidator(_validated_package_name),
    WithJsonSchema({"type": "string", "maxLength": 120}),
]


class WorkspacePackageRequest(JobSelectionMixin):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: str | None = Field(default=None, max_length=256)
    name: PackageName | None = None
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
