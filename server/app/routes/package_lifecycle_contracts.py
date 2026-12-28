from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PackageTargetDeleteOperationCreate(_StrictModel):
    expected_generation: int = Field(ge=1)
    idempotency_key: str = Field(min_length=1, max_length=200)


class PackageLifecycleReleaseRecord(_StrictModel):
    key_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    owner_kind: Literal["release_package_item", "material"]
    owned: bool
    status: Literal["pending", "released", "failed"]
    attempt_count: int = Field(ge=0)
    error_code: str
    error_message: str
    created_at: str | None = None
    updated_at: str | None = None
    released_at: str | None = None


class PackageLifecycleOperationRecord(_StrictModel):
    id: str
    kind: Literal["source_tombstone", "target_delete"]
    status: Literal["pending", "completed", "failed"]
    source_workspace_id: str
    source_package_id: int = Field(ge=1)
    target_workspace_id: str
    target_id: str | None = None
    requested_by: str
    expected_generation: int = Field(ge=0)
    released_count: int = Field(ge=0)
    pending_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    created_at: str | None = None
    updated_at: str | None = None
    resolved_at: str | None = None
    releases: list[PackageLifecycleReleaseRecord]


class PackageLifecycleOperationResponse(_StrictModel):
    operation: PackageLifecycleOperationRecord
