"""Package-share manifest and target-material verification for run expansion."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from server.app.db.rowmap import parse_object
from server.app.services.job_errors import ConflictError, InvalidOperationError, NotFoundError

RUN_ITEMS_MAX_BYTES = 64 * 1024 * 1024
_SOURCE_FIELDS = (
    "source_package_item_id",
    "source_job_id",
    "source_workflow_revision_id",
    "source_node_key",
    "source_artifact_name",
    "source_artifact_version",
    "source_content_hash",
    "target_bundle_id",
    "target_material_id",
    "target_content_hash",
)


def _object_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise InvalidOperationError(f"Duplicate JSON key: {key!r}")
        result[key] = value
    return result


def parse_json_strict(payload: bytes, label: str) -> Any:
    try:
        return json.loads(payload.decode("utf-8"), object_pairs_hook=_object_without_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidOperationError(f"{label} must be valid UTF-8 JSON") from exc


def share_context_spec(context: dict[str, Any]) -> dict[str, Any]:
    share = context["share"]
    material = context["material"]
    return {
        "share_id": str(share["id"]),
        "generation": int(share["generation"]),
        "target_generation": int(share["target_generation"]),
        "source_workspace_id": str(share["source_workspace_id"]),
        "source_package_id": int(share["source_package_id"]),
        "manifest_material_id": str(material["id"]),
        "manifest_content_hash": str(material["content_hash"]),
        "bundles": context["bundles"],
        "artifacts": [
            {field: str(row[field]) for field in _SOURCE_FIELDS}
            | {"source_size_bytes": int(row["source_size_bytes"])}
            for row in context["artifacts"]
        ],
    }


def _manifest_bytes(materials_service: Any, material: dict[str, Any]) -> bytes:
    storage = materials_service.storage
    if int(material["size_bytes"]) > RUN_ITEMS_MAX_BYTES:
        raise InvalidOperationError("Package-share manifest exceeds the size limit")
    try:
        stream = storage.open_stream(str(material["storage_key"]))
        payload: bytes = stream.read(RUN_ITEMS_MAX_BYTES + 1)
    except (ClientError, BotoCoreError, OSError) as exc:
        raise InvalidOperationError("Package-share manifest cannot be read") from exc
    if len(payload) > RUN_ITEMS_MAX_BYTES:
        raise InvalidOperationError("Package-share manifest exceeds the size limit")
    if len(payload) != int(material["size_bytes"]) or hashlib.sha256(payload).hexdigest() != str(
        material["content_hash"]
    ):
        raise ConflictError("Package-share manifest bytes differ from their frozen identity")
    return payload


def load_share_context(
    materials_service: Any, sources: Any, workspace_id: str, material_id: str
) -> dict[str, Any]:
    material, provenances = sources.load_manifest(workspace_id, material_id)
    if not material or str(material["status"]) != "ready":
        raise NotFoundError("Package-share manifest material not found or not ready")
    payload = _manifest_bytes(materials_service, material)
    document = parse_json_strict(payload, "Package-share manifest")
    for provenance in provenances:
        details = parse_object(provenance.get("provenance_json"))
        share, rows = sources.load_share(
            workspace_id,
            str(provenance["operation_id"]),
            int(str(provenance["source_version"]) or 0),
        )
        if (
            share is not None
            and share["status"] == "ready"
            and share["authorization_status"] == "active"
            and int(share["current_target_generation"]) == int(share["target_generation"])
        ):
            return _verify_share_context(material, document, provenance, details, share, rows)
    raise ConflictError("Material is not the manifest of a ready package share")


def _verify_share_context(
    material: dict[str, Any],
    document: Any,
    provenance: dict[str, Any],
    details: dict[str, Any],
    share: dict[str, Any],
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    expected_top = {
        "format",
        "share_id",
        "generation",
        "source_workspace_id",
        "source_package_id",
        "package_manifest_hash",
        "target_workspace_id",
        "jobs",
    }
    if not isinstance(document, dict) or set(document) != expected_top:
        raise ConflictError("Package-share manifest has an unsupported shape")
    checks = (
        document.get("format") == "agent-legion-package-share-v1"
        and document.get("share_id") == str(share["id"])
        and document.get("generation") == int(share["generation"])
        and document.get("source_workspace_id") == str(share["source_workspace_id"])
        and document.get("source_package_id") == int(share["source_package_id"])
        and document.get("package_manifest_hash") == str(share["package_manifest_hash"])
        and document.get("target_workspace_id") == str(share["target_workspace_id"])
        and str(provenance["source_workspace_id"]) == str(share["source_workspace_id"])
        and str(provenance["source_hash"]) == str(material["content_hash"])
        and str(details.get("source_package_id")) == str(share["source_package_id"])
        and str(details.get("package_manifest_hash")) == str(share["package_manifest_hash"])
    )
    receipt = parse_object(share.get("receipt_json"))
    if not checks or str(receipt.get("manifest_material_id") or "") != str(material["id"]):
        raise ConflictError("Package-share manifest provenance does not match its receipt")
    artifacts = [row for row in rows if row["item_kind"] == "artifact"]
    by_id = {str(row["source_package_item_id"]): row for row in artifacts}
    if len(by_id) != len(artifacts) or not artifacts:
        raise ConflictError("Package-share manifest has missing or duplicate artifact identities")
    members = {
        (str(row["bundle_id"]), str(row["material_id"]), str(row["path"]))
        for row in share.get("_bundle_members", [])
    }
    target_materials = {str(row["id"]): row for row in share.get("_target_materials", [])}
    artifact_provenances = {
        str(row["source_id"]): row for row in share.get("_artifact_provenances", [])
    }
    bundles: dict[str, str] = {}
    manifest_ids: set[str] = set()
    jobs = document.get("jobs")
    if not isinstance(jobs, list):
        raise ConflictError("Package-share manifest jobs must be a list")
    for job in jobs:
        if not isinstance(job, dict) or set(job) != {"job_id", "bundle_id", "items"}:
            raise ConflictError("Package-share manifest contains an invalid source job")
        source_job = str(job["job_id"])
        bundle_id = str(job["bundle_id"])
        if (
            not source_job
            or not bundle_id
            or source_job in bundles
            or not isinstance(job["items"], list)
        ):
            raise ConflictError("Package-share manifest contains duplicate source jobs or bundles")
        bundles[source_job] = bundle_id
        for entry in job["items"]:
            expected_keys = {
                "package_item_id",
                "workflow_revision_id",
                "node_key",
                "artifact_name",
                "artifact_version",
                "content_hash",
                "size_bytes",
                "path",
            }
            if not isinstance(entry, dict) or set(entry) != expected_keys:
                raise ConflictError(
                    "Package-share manifest contains an invalid artifact descriptor"
                )
            source_id = str(entry["package_item_id"])
            row = by_id.get(source_id)
            if row is None or source_id in manifest_ids:
                raise ConflictError(
                    "Package-share manifest references an unknown or duplicate artifact"
                )
            manifest_ids.add(source_id)
            target = target_materials.get(str(row["target_material_id"]))
            artifact_provenance = artifact_provenances.get(source_id)
            provenance_details = (
                parse_object(artifact_provenance["provenance_json"])
                if artifact_provenance is not None
                else {}
            )
            comparisons = (
                target is not None
                and str(target["workspace_id"]) == str(share["target_workspace_id"])
                and str(target["status"]) == "ready"
                and str(target["content_hash"]) == str(row["target_content_hash"]),
                artifact_provenance is not None
                and str(artifact_provenance["material_id"]) == str(row["target_material_id"])
                and str(artifact_provenance["source_workspace_id"])
                == str(share["source_workspace_id"])
                and str(artifact_provenance["source_version"])
                == str(row["source_artifact_version"])
                and str(artifact_provenance["source_hash"]) == str(row["source_content_hash"])
                and str(provenance_details.get("source_job_id")) == source_job
                and str(provenance_details.get("source_package_id"))
                == str(share["source_package_id"]),
                str(row["source_job_id"]) == source_job,
                str(row["target_bundle_id"]) == bundle_id,
                str(row["source_workflow_revision_id"]) == str(entry["workflow_revision_id"]),
                str(row["source_node_key"]) == str(entry["node_key"]),
                str(row["source_artifact_name"]) == str(entry["artifact_name"]),
                str(row["source_artifact_version"]) == str(entry["artifact_version"]),
                str(row["source_content_hash"]) == str(entry["content_hash"]),
                str(row["target_content_hash"]) == str(entry["content_hash"]),
                int(row["source_size_bytes"]) == int(entry["size_bytes"]),
                (bundle_id, str(row["target_material_id"]), str(entry["path"])) in members,
            )
            if not all(comparisons):
                raise ConflictError(
                    "Package-share manifest artifact does not match shared materials"
                )
    if manifest_ids != set(by_id) or {str(row["source_job_id"]) for row in artifacts} != set(
        bundles
    ):
        raise ConflictError("Package-share manifest omits shared source jobs or artifacts")
    return {"material": material, "share": share, "artifacts": artifacts, "bundles": bundles}
