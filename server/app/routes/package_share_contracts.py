from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class PackageShareCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_workspace_id: str = Field(min_length=1, max_length=64)
    idempotency_key: str = Field(min_length=1, max_length=200)


class PackageShareBundleRecord(BaseModel):
    id: str
    source_job_id: str
    file_count: int = Field(ge=1)


class PackageShareReceipt(BaseModel):
    id: str
    source_workspace_id: str
    source_package_id: int
    target_workspace_id: str
    status: str
    generation: int = Field(ge=1)
    package_manifest_hash: str
    manifest_material_id: str | None = None
    bundles: list[PackageShareBundleRecord] = Field(default_factory=list)
    error_code: str = ""
    error_message: str = ""
    created_by: str
    created_at: str | None = None
    updated_at: str | None = None
    finished_at: str | None = None


class PackageShareResponse(BaseModel):
    share: PackageShareReceipt


class MaterialProvenanceRecord(BaseModel):
    id: str
    material_id: str
    workspace_id: str
    source_kind: str
    source_workspace_id: str
    source_id: str
    source_version: str
    source_hash: str
    operation_id: str
    details: dict[str, Any]
    created_at: str | None = None


class MaterialProvenanceResponse(BaseModel):
    provenances: list[MaterialProvenanceRecord]
