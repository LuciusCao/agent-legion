from __future__ import annotations

import hashlib
import io
import json
from typing import Any

import pytest

from shared.material_cache import MaterializeError
from shared.resource_manifest import SHARED_RESOURCE_CLAIM_FORMAT, resource_manifest_hash


def manifest_for_resources(resources: dict[str, list[tuple[str, bytes, str]]]) -> dict[str, Any]:
    pins = []
    for resource_id, source_files in resources.items():
        files = [
            {
                "path": path,
                "sha256": hashlib.sha256(payload).hexdigest(),
                "size_bytes": len(payload),
                "content_type": content_type,
                "download_url": f"https://objects.test/{resource_id}/{path}",
            }
            for path, payload, content_type in source_files
        ]
        pins.append(
            {
                "resource_id": resource_id,
                "version": 4,
                "manifest_hash": resource_manifest_hash(files),
                "files": files,
            }
        )
    return {
        "node_key": "prepare",
        "shared_resources": list(resources),
        "runtime_context": {
            "job": {
                "id": "job-1",
                "workflow_definition_snapshot_json": json.dumps(
                    {"nodes": {"prepare": {"shared_resources": list(resources)}}}
                ),
            },
            "shared_resources": {
                "format": SHARED_RESOURCE_CLAIM_FORMAT,
                "pins": pins,
            },
        },
    }


def objects_for_manifest(manifest: dict[str, Any]) -> dict[str, bytes]:
    result = {}
    for pin in manifest["runtime_context"]["shared_resources"]["pins"]:
        for file in pin["files"]:
            result[file["download_url"]] = file["expected_payload"]
    return result


def attach_manifest_payloads(
    manifest: dict[str, Any], resources: dict[str, list[tuple[str, bytes, str]]]
):
    for pin in manifest["runtime_context"]["shared_resources"]["pins"]:
        by_path = {path: payload for path, payload, _ in resources[pin["resource_id"]]}
        for file in pin["files"]:
            file["expected_payload"] = by_path[file["path"]]
    return manifest


def install_manifest_downloads(monkeypatch: pytest.MonkeyPatch, objects: dict[str, bytes]):
    opened: list[str] = []

    def open_download(url: str, *, if_match: str = ""):
        opened.append(url)
        if url not in objects:
            raise MaterializeError("shared resource download failed with HTTP 404")
        return io.BytesIO(objects[url])

    monkeypatch.setattr("worker.resource_fetch._open_download", open_download)
    return opened
