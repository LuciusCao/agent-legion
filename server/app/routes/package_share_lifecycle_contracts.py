from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PackageShareTargetRecord(_StrictModel):
    id: str
    source_package_id: int = Field(ge=1)
    target_workspace_id: str
    package_manifest_hash: str
    latest_available: bool
    status: Literal["active", "revoked", "deleted"]
    generation: int = Field(ge=1)
    latest_share_id: str | None = None
    latest_share_status: Literal["copying", "ready", "failed"] | None = None
    latest_share_generation: int | None = Field(default=None, ge=1)
    created_at: str | None = None
    updated_at: str | None = None
    revoked_by: str | None = None
    revoked_at: str | None = None


class PackageShareTargetsResponse(_StrictModel):
    targets: list[PackageShareTargetRecord]


class PackageShareRevokeOperationCreate(_StrictModel):
    expected_generation: int = Field(ge=1)
    idempotency_key: str = Field(min_length=1, max_length=200)
    ttl_seconds: int = Field(default=3600, ge=60, le=86400)


class PackageShareLifecycleOperationConfirm(_StrictModel):
    expected_payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_version: int = Field(ge=1)
    confirmation_key: str = Field(min_length=1, max_length=200)


class PackageShareRevokeResult(_StrictModel):
    changed: bool
    target_id: str
    generation: int = Field(ge=1)
    status: Literal["revoked"]
    revoked_by: str
    revoked_at: str | None = None


class PackageShareLifecycleOperationRecord(_StrictModel):
    id: str
    target_id: str
    kind: Literal["revoke"]
    status: Literal["pending", "confirmed", "cancelled", "expired"]
    version: int = Field(ge=1)
    requested_by: str
    confirmed_by: str | None = None
    expected_generation: int = Field(ge=1)
    payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmation_key: str | None = None
    result: PackageShareRevokeResult | None = None
    created_at: str | None = None
    expires_at: str
    resolved_at: str | None = None


class PackageShareLifecycleOperationResponse(_StrictModel):
    operation: PackageShareLifecycleOperationRecord
