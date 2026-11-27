"""Pure planning for one package-share generation."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from server.app.services.job_errors import ConflictError, InvalidOperationError, NotFoundError
from server.app.services.material_bundles import MAX_BUNDLE_MEMBERS, validate_member_path
from server.app.services.verified_object_copy import ObjectCopySpec

_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class SharePlan:
    share: dict[str, Any]
    items: list[dict[str, Any]]
    intents: list[dict[str, Any]]
    copy_specs: list[ObjectCopySpec]
    payloads: dict[str, tuple[bytes, str]]
    bundles: list[dict[str, Any]]
    reuse: dict[str, str]
    receipt: dict[str, Any]


def request_fingerprint(
    *,
    source_workspace_id: str,
    source_package_id: int,
    package_manifest_hash: str,
    target_workspace_id: str,
    created_by: str,
) -> str:
    document = {
        "format": "agent-legion-package-share-request-v1",
        "source_workspace_id": source_workspace_id,
        "source_package_id": source_package_id,
        "package_manifest_hash": package_manifest_hash,
        "target_workspace_id": target_workspace_id,
        "created_by": created_by,
    }
    raw = json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def require_shareable_package(package: dict[str, Any] | None) -> dict[str, Any]:
    if package is None or package.get("kind") != "immutable":
        raise NotFoundError("Immutable package not found")
    if package.get("status") not in {"ready", "ready_with_failures"} or not package.get(
        "package_manifest_hash"
    ):
        raise ConflictError("Only a ready immutable package can be shared")
    return package


def _member_path(item: dict[str, Any]) -> str:
    entry_path = str(item["entry_path"])
    prefix = f"{item['job_id']}/"
    relative = entry_path[len(prefix) :] if entry_path.startswith(prefix) else entry_path
    return validate_member_path(relative)


def _check_source_item(package: dict[str, Any], item: dict[str, Any]) -> None:
    expected_prefix = f"release-packages/{package['workspace_id']}/{package['id']}/"
    key = str(item["storage_key"])
    if (
        item.get("status") != "ready"
        or not key.startswith(expected_prefix)
        or not key.endswith("/raw")
    ):
        raise ConflictError("Package contains an item without a package-owned ready raw snapshot")
    if not _SHA256.fullmatch(str(item["content_hash"])) or int(item["size_bytes"]) < 0:
        raise ConflictError("Package contains an item without a verified raw identity")


def validate_bundle_fanout(source_items: list[dict[str, Any]]) -> None:
    counts: dict[str, int] = {}
    for item in source_items:
        job_id = str(item["job_id"])
        counts[job_id] = counts.get(job_id, 0) + 1
        if counts[job_id] > MAX_BUNDLE_MEMBERS:
            raise InvalidOperationError(
                f"Source job {job_id} has {counts[job_id]} bundle members, "
                f"exceeding the {MAX_BUNDLE_MEMBERS} limit"
            )


def build_share_plan(
    *,
    package: dict[str, Any],
    source_items: list[dict[str, Any]],
    target_workspace_id: str,
    idempotency_key: str,
    created_by: str,
    share_id: str,
    generation: int,
    reuse: dict[str, str],
    source_etags: dict[str, str],
) -> SharePlan:
    """Freeze all IDs/keys/manifest bytes before staging any material intent."""
    validate_bundle_fanout(source_items)
    if not source_items:
        raise InvalidOperationError("A shareable package has no successful artifacts")
    target_by_hash: dict[str, dict[str, Any]] = {}
    items: list[dict[str, Any]] = []
    bundles_by_job: dict[str, dict[str, Any]] = {}
    for seq, source in enumerate(source_items):
        _check_source_item(package, source)
        digest = str(source["content_hash"])
        target = target_by_hash.get(digest)
        if target is None:
            material_id = reuse.get(digest) or uuid.uuid4().hex
            filename = PurePosixPath(str(source["artifact_name"])).name or "artifact.bin"
            storage_key = (
                ""
                if digest in reuse
                else f"{target_workspace_id}/{digest}/v2g0/m_{material_id}/share-{uuid.uuid4().hex}"
            )
            target = {
                "material_id": material_id,
                "source_item_id": str(source["id"]),
                "filename": filename,
                "content_type": "application/octet-stream",
                "content_hash": digest,
                "size_bytes": int(source["size_bytes"]),
                "storage_key": storage_key,
            }
            target_by_hash[digest] = target
        job_id = str(source["job_id"])
        bundle = bundles_by_job.get(job_id)
        if bundle is None:
            bundle = {
                "id": uuid.uuid4().hex,
                "source_job_id": job_id,
                "name": f"{job_id} (package {package['id']})",
                "members": [],
            }
            bundles_by_job[job_id] = bundle
        item_id = uuid.uuid4().hex
        path = _member_path(source)
        row = {
            "id": item_id,
            "share_id": share_id,
            "generation": generation,
            "seq": seq,
            "item_kind": "artifact",
            "source_package_item_id": str(source["id"]),
            "source_job_id": job_id,
            "source_workflow_revision_id": str(source["workflow_revision_id"]),
            "source_node_key": str(source["node_key"]),
            "source_artifact_name": str(source["artifact_name"]),
            "source_artifact_version": str(source["artifact_version"]),
            "source_entry_path": str(source["entry_path"]),
            "source_storage_key": str(source["storage_key"]),
            "source_etag": source_etags.get(str(source["id"]), ""),
            "source_content_hash": digest,
            "source_size_bytes": int(source["size_bytes"]),
            "target_bundle_id": bundle["id"],
            "target_material_id": target["material_id"],
            "target_storage_key": target["storage_key"],
            "target_content_hash": digest,
            "target_size_bytes": int(source["size_bytes"]),
            "member_path": path,
            "status": "pending",
        }
        items.append(row)
        bundle["members"].append(row)

    bundles = list(bundles_by_job.values())
    manifest = {
        "format": "agent-legion-package-share-v1",
        "share_id": share_id,
        "generation": generation,
        "source_workspace_id": str(package["workspace_id"]),
        "source_package_id": int(package["id"]),
        "package_manifest_hash": str(package["package_manifest_hash"]),
        "target_workspace_id": target_workspace_id,
        "jobs": [
            {
                "job_id": bundle["source_job_id"],
                "bundle_id": bundle["id"],
                "items": [
                    {
                        "package_item_id": item["source_package_item_id"],
                        "workflow_revision_id": item["source_workflow_revision_id"],
                        "node_key": item["source_node_key"],
                        "artifact_name": item["source_artifact_name"],
                        "artifact_version": item["source_artifact_version"],
                        "content_hash": item["source_content_hash"],
                        "size_bytes": item["source_size_bytes"],
                        "path": item["member_path"],
                    }
                    for item in bundle["members"]
                ],
            }
            for bundle in bundles
        ],
    }
    payload = json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
    manifest_hash = hashlib.sha256(payload).hexdigest()
    manifest_id = uuid.uuid4().hex
    manifest_key = f"{target_workspace_id}/{manifest_hash}/v2g0/m_{manifest_id}/manifest.json"
    manifest_item = {
        "id": uuid.uuid4().hex,
        "share_id": share_id,
        "generation": generation,
        "seq": len(items),
        "item_kind": "manifest",
        "source_content_hash": manifest_hash,
        "source_size_bytes": len(payload),
        "target_material_id": manifest_id,
        "target_storage_key": manifest_key,
        "target_content_hash": manifest_hash,
        "target_size_bytes": len(payload),
        "status": "pending",
    }
    items.append(manifest_item)
    intents_by_hash: dict[str, dict[str, Any]] = {}
    for target in target_by_hash.values():
        if target["storage_key"]:
            intents_by_hash[target["content_hash"]] = dict(target)
    intents_by_hash[manifest_hash] = {
        "material_id": manifest_id,
        "filename": f"package-{package['id']}-share-{generation}.json",
        "content_type": "application/json",
        "content_hash": manifest_hash,
        "size_bytes": len(payload),
        "storage_key": manifest_key,
    }
    copy_specs = [
        ObjectCopySpec(
            source_key=str(source["storage_key"]),
            destination_key=target_by_hash[str(source["content_hash"])]["storage_key"],
            source_etag=source_etags[str(source["id"])],
            expected_size_bytes=int(source["size_bytes"]),
            expected_sha256=str(source["content_hash"]),
        )
        for source in source_items
        if str(source["content_hash"]) in intents_by_hash
        and target_by_hash[str(source["content_hash"])]["source_item_id"] == str(source["id"])
    ]
    share = {
        "id": share_id,
        "source_workspace_id": str(package["workspace_id"]),
        "source_package_id": int(package["id"]),
        "target_workspace_id": target_workspace_id,
        "idempotency_key": idempotency_key,
        "request_hash": request_fingerprint(
            source_workspace_id=str(package["workspace_id"]),
            source_package_id=int(package["id"]),
            package_manifest_hash=str(package["package_manifest_hash"]),
            target_workspace_id=target_workspace_id,
            created_by=created_by,
        ),
        "package_manifest_hash": str(package["package_manifest_hash"]),
        "generation": generation,
        "created_by": created_by,
    }
    receipt = {
        "manifest_material_id": manifest_id,
        "bundles": [
            {
                "id": bundle["id"],
                "source_job_id": bundle["source_job_id"],
                "file_count": len(bundle["members"]),
            }
            for bundle in bundles
        ],
    }
    return SharePlan(
        share=share,
        items=items,
        intents=list(intents_by_hash.values()),
        copy_specs=copy_specs,
        payloads={manifest_key: (payload, "application/json")},
        bundles=bundles,
        reuse=reuse,
        receipt=receipt,
    )
