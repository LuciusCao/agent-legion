"""Persistent upload marker v2 and URL-free artifact spool metadata."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from worker.artifact.upload_errors import DirectUploadError

if TYPE_CHECKING:
    from worker.upload.task import UploadTask

_PENDING_VERSION = 2
_REQUIRED_V2_KEYS = {
    "job_id",
    "workspace_id",
    "execution_generation",
    "expected_outputs",
    "artifact_uploads",
    "artifact_spool",
}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def scrubbed_uploads(task: UploadTask) -> dict[str, Any]:
    """Strip URLs and retain malformed entries as null for deterministic rejection."""
    return {
        str(name): (
            {"storage_key": str(spec.get("storage_key") or "")}
            if isinstance(spec, Mapping)
            else None
        )
        for name, spec in task.artifact_uploads.items()
    }


def ensure_record(task: UploadTask, name: str) -> dict[str, Any]:
    record = task.artifact_spool.get(name)
    if record is None:
        raw_spec = task.artifact_uploads.get(name) or {}
        spec = raw_spec if isinstance(raw_spec, dict) else {}
        record = {
            "name": name,
            "storage_key": str(spec.get("storage_key") or ""),
            "size_bytes": 0,
            "sha256": "",
            "spooled_at": _now(),
            "attempt": 0,
            "uploaded": False,
        }
        task.artifact_spool[name] = record
    return record


def begin_attempt(task: UploadTask, name: str) -> None:
    record = ensure_record(task, name)
    record["attempt"] = int(record.get("attempt", 0)) + 1
    record["uploaded"] = False


def record_prepared(task: UploadTask, name: str, content_hash: str, size_bytes: int) -> None:
    record = ensure_record(task, name)
    record["sha256"] = content_hash
    record["size_bytes"] = int(size_bytes)


def record_uploaded(task: UploadTask, name: str, ref: dict[str, Any]) -> None:
    record = ensure_record(task, name)
    record.update(
        sha256=str(ref["content_hash"]),
        size_bytes=int(ref["size_bytes"]),
        storage_key=str(ref["storage_key"]),
        uploaded=True,
    )


def completed_refs(task: UploadTask) -> dict[str, dict[str, Any]]:
    return {
        name: {
            "storage_key": str(record["storage_key"]),
            "size_bytes": int(record["size_bytes"]),
            "content_hash": str(record["sha256"]),
        }
        for name, record in task.artifact_spool.items()
        if record.get("uploaded")
    }


def validate_upload_specs(task: UploadTask) -> None:
    for spec in task.artifact_uploads.values():
        if not isinstance(spec, Mapping):
            raise DirectUploadError(
                f"artifact upload spec has unexpected type {type(spec).__name__}"
            )


def apply_refreshed(task: UploadTask, refreshed: dict[str, Any]) -> None:
    validate_upload_specs(task)
    expected = set(task.artifact_uploads)
    if set(refreshed) != expected:
        raise DirectUploadError("artifact upload refresh names do not match the spool marker")
    checked: dict[str, dict[str, Any]] = {}
    for name, old in task.artifact_uploads.items():
        spec = refreshed[name]
        if not isinstance(spec, dict):
            raise DirectUploadError(f"artifact upload refresh spec is invalid for {name!r}")
        expected_key = str(old.get("storage_key") or "")
        if str(spec.get("storage_key") or "") != expected_key or not expected_key:
            raise DirectUploadError(f"artifact upload refresh storage_key mismatch for {name!r}")
        if not str(spec.get("url") or ""):
            raise DirectUploadError(f"artifact upload refresh URL is missing for {name!r}")
        checked[name] = dict(spec)
    task.artifact_uploads = checked


def to_json(task: UploadTask) -> dict[str, Any]:
    uploads = scrubbed_uploads(task)
    for name in uploads:
        ensure_record(task, name)
    return {
        "version": _PENDING_VERSION,
        "execution_id": task.execution_id,
        "lease_id": task.lease_id,
        "job_id": task.job_id,
        "workspace_id": task.workspace_id,
        "execution_generation": int(task.execution_generation),
        "node_key": task.node_key,
        "status_fields": task.status_fields,
        "kind": task.kind,
        "exec_kind": task.exec_kind,
        "code_result": task.code_result,
        "exit_code": task.exit_code,
        "expected_outputs": list(task.expected_outputs),
        "command": list(task.command),
        "prebuilt_metadata": task.prebuilt_metadata,
        "max_archive_bytes": int(task.max_archive_bytes),
        "artifact_uploads": uploads,
        "artifact_spool": [task.artifact_spool[name] for name in sorted(task.artifact_spool)],
    }


def _string_list(payload: dict[str, Any], key: str, *, artifact_paths: bool = False) -> list[str]:
    value = payload.get(key, [])
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"upload marker {key} must be a list of strings")
    if artifact_paths:
        for item in value:
            relative = PurePosixPath(item)
            if not item or relative.is_absolute() or ".." in relative.parts:
                raise ValueError(f"upload marker {key} contains an unsafe artifact path")
    return value


def from_json(payload: dict[str, Any], work_root: Path) -> UploadTask:
    from worker.upload.task import UploadTask

    version = int(payload.get("version", 0))
    if version not in (1, _PENDING_VERSION):
        raise ValueError(f"unsupported upload marker version: {payload.get('version')!r}")
    if version == _PENDING_VERSION and not _REQUIRED_V2_KEYS.issubset(payload):
        raise ValueError("upload marker v2 is missing artifact identity fields")
    execution_id = str(payload["execution_id"])
    uploads = scrubbed_uploads_from_payload(payload.get("artifact_uploads")) if version == 2 else {}
    records = _read_records(payload.get("artifact_spool")) if version == 2 else {}
    return UploadTask(
        execution_id=execution_id,
        lease_id=str(payload["lease_id"]),
        execution_dir=work_root / execution_id,
        job_id=str(payload.get("job_id") or ""),
        workspace_id=str(payload.get("workspace_id") or ""),
        execution_generation=int(payload.get("execution_generation", 0)),
        node_key=str(payload["node_key"]),
        status_fields={str(k): str(v) for k, v in dict(payload["status_fields"]).items()},
        kind=str(payload["kind"]),
        exec_kind=str(payload.get("exec_kind") or "agent"),
        code_result=payload.get("code_result"),
        exit_code=int(payload.get("exit_code", 1)),
        expected_outputs=tuple(_string_list(payload, "expected_outputs", artifact_paths=True)),
        command=tuple(_string_list(payload, "command")),
        prebuilt_metadata=payload.get("prebuilt_metadata"),
        max_archive_bytes=int(payload.get("max_archive_bytes") or 0),
        max_archive_bytes_restored=True,
        artifact_uploads=uploads,
        artifact_spool=records,
        marker_version=version,
    )


def scrubbed_uploads_from_payload(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("upload marker artifact_uploads must be an object")
    result: dict[str, Any] = {}
    for name, spec in raw.items():
        if not isinstance(spec, Mapping):
            result[str(name)] = None
            continue
        if not str(spec.get("storage_key") or ""):
            raise ValueError(f"upload marker has an invalid artifact spec for {name!r}")
        result[str(name)] = {"storage_key": str(spec["storage_key"])}
    return result


def _read_records(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, list):
        raise ValueError("upload marker artifact_spool must be a list")
    records: dict[str, dict[str, Any]] = {}
    required = {"name", "storage_key", "size_bytes", "sha256", "spooled_at", "attempt", "uploaded"}
    for item in raw:
        if not isinstance(item, dict) or not required.issubset(item):
            raise ValueError("upload marker has an invalid artifact spool record")
        name = str(item["name"])
        records[name] = {
            "name": name,
            "storage_key": str(item["storage_key"]),
            "size_bytes": int(item["size_bytes"]),
            "sha256": str(item["sha256"]),
            "spooled_at": str(item["spooled_at"]),
            "attempt": int(item["attempt"]),
            "uploaded": bool(item["uploaded"]),
        }
    return records
