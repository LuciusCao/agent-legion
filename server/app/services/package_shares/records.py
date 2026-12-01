"""Public, storage-key-free package-share receipts and provenance."""

from __future__ import annotations

import json
from typing import Any

from server.app.db.rowmap import iso_optional

_PUBLIC_FAILURE_DETAILS = {
    "destination_hash_mismatch": "Destination content hash differs from the frozen package item",
    "destination_size_mismatch": "Destination size differs from the frozen package item",
    "source_precondition_failed": "Source object changed before copying",
    "source_missing": "Package raw snapshot is unavailable",
    "source_size_mismatch": "Source size differs from the frozen package item",
    "publication_failed": "Package share publication failed",
}


def safe_failure_detail(code: str) -> str:
    return _PUBLIC_FAILURE_DETAILS.get(code, "Verified material copy or publication failed")


def share_record(row: dict[str, Any]) -> dict[str, Any]:
    receipt = json.loads(str(row.get("receipt_json") or "{}"))
    return {
        "id": str(row["id"]),
        "source_workspace_id": str(row["source_workspace_id"]),
        "source_package_id": int(row["source_package_id"]),
        "target_workspace_id": str(row["target_workspace_id"]),
        "status": str(row["status"]),
        "generation": int(row["generation"]),
        "package_manifest_hash": str(row["package_manifest_hash"]),
        "manifest_material_id": receipt.get("manifest_material_id"),
        "bundles": receipt.get("bundles") or [],
        "error_code": str(row.get("error_code") or ""),
        "error_message": str(row.get("error_message") or ""),
        "created_by": str(row["created_by"]),
        "created_at": iso_optional(row["created_at"]),
        "updated_at": iso_optional(row["updated_at"]),
        "finished_at": iso_optional(row.get("finished_at")),
    }


def provenance_record(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "material_id": str(row["material_id"]),
        "workspace_id": str(row["workspace_id"]),
        "source_kind": str(row["source_kind"]),
        "source_workspace_id": str(row["source_workspace_id"]),
        "source_id": str(row["source_id"]),
        "source_version": str(row["source_version"]),
        "source_hash": str(row["source_hash"]),
        "operation_id": str(row["operation_id"]),
        "details": json.loads(str(row["provenance_json"] or "{}")),
        "created_at": iso_optional(row["created_at"]),
    }
