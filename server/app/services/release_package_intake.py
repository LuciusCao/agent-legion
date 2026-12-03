"""Acceptance-time frozen selection for immutable release packages (#120).

Only genuinely absent v108-auto optional generic sources may skip. Registered
but unreadable or unverifiable sources and every required name stay fail-closed.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import PurePosixPath
from typing import Any, BinaryIO, cast

from server.app.fs_safety import open_dir_beneath, open_regular_at
from server.app.jobs.queries.workspace_release_manifests import (
    WorkspaceReleaseManifestQueries,
    release_manifest_hash,
)
from server.app.services.job_artifact_names import canonical_downloadable_artifact_name
from server.app.services.job_errors import ConflictError, InvalidOperationError, NotFoundError
from server.app.services.job_selection_resolver import (
    EmptyJobSelectionError,
    resolve_batch_selection,
)
from server.app.services.workspace_package_create import WORKSPACE_PACKAGE_FILES
from server.app.services.workspace_release_manifests import release_manifest_optional_names
from server.app.storage_paths import resolve_job_dir


class ReleasePackageIntakeError(Exception):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(message)


class ReleasePackageConflictError(ConflictError):
    def __init__(self, message: str, **payload: Any) -> None:
        self.payload = {"message": message, **payload}
        super().__init__(message)


def _canonical_request(value: dict[str, Any]) -> str:
    document = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(document.encode("utf-8")).hexdigest()


def _normalized_ids(job_ids: list[str] | None) -> list[str]:
    return list(dict.fromkeys(value.strip() for value in job_ids or [] if value.strip()))


def _artifact_version(storage_key: str) -> str:
    parts = PurePosixPath(storage_key).parts
    for index, part in enumerate(parts[:-1]):
        if part == ".v" and index + 1 < len(parts) - 1:
            return parts[index + 1]
    return ""


def _hash_stream(stream: BinaryIO) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    while chunk := stream.read(1 << 20):
        size += len(chunk)
        digest.update(chunk)
    return size, digest.hexdigest()


@contextmanager
def _open_local_artifact(job: dict[str, Any], jobs_dir: Any, name: str) -> Iterator[BinaryIO]:
    job_dir = resolve_job_dir(job, jobs_dir)
    parts = PurePosixPath(name).parts
    with open_dir_beneath(job_dir, parts[:-1]) as parent:
        descriptor = open_regular_at(parent, parts[-1])
        with os.fdopen(descriptor, "rb") as stream:
            yield stream


def _job_record(job: dict[str, Any], seq: int, job_id: str) -> dict[str, Any]:
    return {
        "id": uuid.uuid4().hex,
        "seq": seq,
        "job_id": job_id,
        "source_id": str(job.get("source_id") or ""),
        "workflow_revision_id": str(job.get("workflow_revision_id") or ""),
        "workflow_definition_hash": str(job.get("workflow_definition_hash") or ""),
        "workflow_snapshot_json": str(job.get("workflow_definition_snapshot_json") or ""),
        "job_snapshot": dict(job),
        "status": "pending",
        "reason_code": None,
        "message": None,
    }


def _failed_job(seq: int, job_id: str, reason: str, message: str) -> dict[str, Any]:
    return {
        "id": uuid.uuid4().hex,
        "seq": seq,
        "job_id": job_id,
        "source_id": "",
        "workflow_revision_id": "",
        "workflow_definition_hash": "",
        "workflow_snapshot_json": "",
        "job_snapshot": {},
        "status": "failed",
        "reason_code": reason,
        "message": message,
    }


def _node_names(snapshot_json: str) -> dict[str, list[str]]:
    if not snapshot_json:
        return {}
    payload = json.loads(snapshot_json)
    nodes = payload.get("nodes")
    if not isinstance(nodes, dict):
        raise ValueError("frozen workflow snapshot has no nodes object")
    names: dict[str, list[str]] = defaultdict(list)
    for node_key, node in nodes.items():
        outputs = node.get("outputs") or [] if isinstance(node, dict) else []
        if not isinstance(outputs, list):
            raise ValueError("frozen workflow snapshot outputs are invalid")
        for output in outputs:
            names[canonical_downloadable_artifact_name(str(output))].append(str(node_key))
    return dict(names)


class ReleasePackageIntakeService:
    def __init__(self, job_db: Any, settings: Any, object_store: Any = None) -> None:
        self.job_db = job_db
        self.settings = settings
        self.object_store = object_store
        self._manifests = WorkspaceReleaseManifestQueries(job_db)

    def _current_manifest(self, workspace_id: str) -> dict[str, Any]:
        row = self._manifests.get_current(workspace_id)
        if row is None:
            return {
                "id": "",
                "revision": 0,
                "artifact_names": [],
                "manifest_hash": release_manifest_hash([]),
            }
        return {
            "id": str(row["id"]),
            "revision": int(row["revision"]),
            "artifact_names": json.loads(str(row["artifact_names_json"])),
            "optional_artifact_names": release_manifest_optional_names(row),
            "manifest_hash": str(row["manifest_hash"]),
        }

    def _check_existing(
        self, workspace_id: str, key: str, request_hash: str
    ) -> dict[str, Any] | None:
        existing = self.job_db.get_release_package_by_idempotency(workspace_id, key)
        if existing is not None and str(existing["request_hash"]) != request_hash:
            raise ReleasePackageConflictError(
                "idempotency_key was already used for a different release request",
                current_package_id=int(existing["id"]),
            )
        return cast(dict[str, Any] | None, existing)

    def _replayed_acceptance(self, package: dict[str, Any]) -> dict[str, Any]:
        ids = [
            str(job["job_id"]) for job in self.job_db.list_release_package_jobs(int(package["id"]))
        ]
        return {"package": package, "created": False, "job_ids": ids}

    @staticmethod
    def _key(value: str | None) -> str:
        key = (value or "").strip() or uuid.uuid4().hex
        if len(key) > 256:
            raise InvalidOperationError("idempotency_key exceeds 256 characters")
        return key

    def accept(
        self,
        workspace_id: str,
        *,
        job_ids: list[str] | None,
        job_filter: Any = None,
        exclude_ids: Any = (),
        expected_manifest_revision: int | None = None,
        expected_manifest_hash: str | None = None,
        idempotency_key: str | None,
        created_by: str,
    ) -> dict[str, Any]:
        if self.job_db.get_workspace(workspace_id) is None:
            raise NotFoundError("Workspace not found")
        if (expected_manifest_revision is None) != (expected_manifest_hash is None):
            raise InvalidOperationError(
                "expected release manifest revision and hash must be provided together"
            )
        ids = _normalized_ids(job_ids)
        excluded = sorted({value.strip() for value in exclude_ids if value.strip()})
        request_hash = _canonical_request(
            {
                "workspace_id": workspace_id,
                "created_by": created_by,
                "job_ids": ids if job_filter is None else None,
                "filter": asdict(job_filter) if job_filter is not None else None,
                "exclude_ids": excluded,
                "expected_manifest_revision": expected_manifest_revision,
                "expected_manifest_hash": expected_manifest_hash,
                "retry_of_package_id": None,
            }
        )
        key = self._key(idempotency_key)
        existing = self._check_existing(workspace_id, key, request_hash)
        if existing is not None:
            return self._replayed_acceptance(existing)
        if job_filter is not None:
            ids = resolve_batch_selection(
                self.job_db, workspace_id, None, job_filter=job_filter, exclude_ids=excluded
            )
        if not ids:
            raise EmptyJobSelectionError("No job_ids provided or matched by the filter")
        manifest = self._current_manifest(workspace_id)
        if expected_manifest_revision is not None and (
            manifest["revision"] != expected_manifest_revision
            or manifest["manifest_hash"] != expected_manifest_hash
        ):
            current = dict(manifest)
            current.pop("optional_artifact_names", None)
            raise ReleasePackageConflictError(
                "Release manifest revision conflict", current_manifest=current
            )
        return self._insert(
            workspace_id,
            ids=ids,
            manifest=manifest,
            request_hash=request_hash,
            key=key,
            created_by=created_by,
        )

    def accept_retry(
        self,
        workspace_id: str,
        package_id: int,
        *,
        job_ids: list[str] | None = None,
        idempotency_key: str | None,
        created_by: str,
    ) -> dict[str, Any]:
        ids = _normalized_ids(job_ids)
        request_hash = _canonical_request(
            {
                "workspace_id": workspace_id,
                "created_by": created_by,
                "job_ids": ids or None,
                "filter": None,
                "exclude_ids": [],
                "expected_manifest_revision": None,
                "expected_manifest_hash": None,
                "retry_of_package_id": package_id,
            }
        )
        key = self._key(idempotency_key)
        existing = self._check_existing(workspace_id, key, request_hash)
        if existing is not None:
            return self._replayed_acceptance(existing)
        source = self.job_db.get_workspace_package(workspace_id, package_id)
        if source is None or source.get("kind") != "immutable":
            raise NotFoundError("Immutable package not found")
        if not ids:
            ids = [
                str(row["job_id"])
                for row in self.job_db.list_release_package_jobs(package_id)
                if row["status"] == "failed"
            ]
        if not ids:
            raise InvalidOperationError("Package has no failed jobs to retry")
        manifest = {
            "id": str(source["release_manifest_id"]),
            "revision": int(source["release_manifest_revision"]),
            "artifact_names": json.loads(str(source["release_manifest_json"])),
            "manifest_hash": str(source["release_manifest_hash"]),
        }
        if manifest["id"]:
            if (frozen := self._manifests.get_revision(workspace_id, source)) is None:
                raise ReleasePackageConflictError("Release manifest identity is inconsistent")
            manifest["optional_artifact_names"] = release_manifest_optional_names(frozen)
        return self._insert(
            workspace_id,
            ids=ids,
            manifest=manifest,
            request_hash=request_hash,
            key=key,
            created_by=created_by,
            retry_of_package_id=package_id,
        )

    def _insert(
        self,
        workspace_id: str,
        *,
        ids: list[str],
        manifest: dict[str, Any],
        request_hash: str,
        key: str,
        created_by: str,
        retry_of_package_id: int | None = None,
    ) -> dict[str, Any]:
        jobs, items, source_jobs, source_rows = self._freeze_selection(workspace_id, ids, manifest)
        package, created = self.job_db.create_release_package_intent(
            workspace_id=workspace_id,
            idempotency_key=key,
            request_hash=request_hash,
            manifest=manifest,
            jobs=jobs,
            items=items,
            created_by=created_by,
            retry_of_package_id=retry_of_package_id,
            source_jobs=source_jobs,
            source_artifact_rows=source_rows,
        )
        if not created and str(package["request_hash"]) != request_hash:
            raise ReleasePackageConflictError(
                "idempotency_key was already used for a different release request",
                current_package_id=int(package["id"]),
            )
        if not created:
            return self._replayed_acceptance(package)
        return {"package": package, "created": True, "job_ids": ids}

    def _freeze_selection(
        self, workspace_id: str, ids: list[str], manifest: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], ...]:
        names = manifest["artifact_names"]
        optional_names = frozenset(manifest.get("optional_artifact_names", []))
        source_job_rows = self.job_db.list_jobs_by_ids(workspace_id, ids)
        source_jobs = {str(job["id"]): job for job in source_job_rows}
        artifact_rows: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(
            lambda: defaultdict(list)
        )
        source_artifact_rows = self.job_db.list_release_artifact_rows(workspace_id, ids)
        for row in source_artifact_rows:
            try:
                name = canonical_downloadable_artifact_name(str(row["name"]))
            except ValueError:
                continue
            artifact_rows[str(row["job_id"])][name].append(row)
        frozen_jobs: list[dict[str, Any]] = []
        frozen_items: list[dict[str, Any]] = []
        for seq, job_id in enumerate(ids):
            source = source_jobs.get(job_id)
            if source is None:
                frozen_jobs.append(_failed_job(seq, job_id, "not_found", "Job not found"))
                continue
            if source.get("status") != "completed":
                frozen_jobs.append(
                    _failed_job(seq, job_id, "not_completed", "Job is not completed")
                )
                continue
            job = _job_record(source, seq, job_id)
            try:
                job_items, failure = self._freeze_job_items(
                    job, artifact_rows.get(job_id, {}), names, optional_names
                )
            except ReleasePackageIntakeError as exc:
                job_items, failure = [], (exc.reason_code, str(exc))
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                job_items, failure = [], ("artifact_read_failed", str(exc))
            if failure is not None:
                job["status"] = "failed"
                job["reason_code"], job["message"] = failure
                job_items = []
            elif not job_items:
                job["status"] = "failed"
                job["reason_code"] = "empty_release_manifest" if not names else "artifact_missing"
                job["message"] = (
                    "Release manifest is empty"
                    if not names
                    else "No declared artifacts are available for this job"
                )
            frozen_jobs.append(job)
            frozen_items.extend(job_items)
        for item_seq, item in enumerate(frozen_items):
            item["seq"] = item_seq
        return frozen_jobs, frozen_items, source_job_rows, source_artifact_rows

    def _remote_identity(self, row: dict[str, Any]) -> tuple[int, str]:
        content_hash = str(row.get("content_hash") or "")
        if content_hash:
            return int(row["size_bytes"]), content_hash
        if self.object_store is None or getattr(self.object_store, "enabled", False) is False:
            raise ReleasePackageIntakeError(
                "source_version_unavailable",
                "Hashless source artifacts require a readable object store",
            )
        try:
            with self.object_store.open_stream(row) as stream:
                size, content_hash = _hash_stream(stream)
        except Exception as exc:
            # #204 broad-except audit: legacy hashless intake spans the storage SDK,
            # gzip decoder and fake-store failures; all mean this exact source cannot
            # be pinned, so the selected job fails before any package item is admitted.
            raise ReleasePackageIntakeError(
                "source_version_unavailable", "Hashless source artifact cannot be verified"
            ) from exc
        if not str(row["storage_key"]).endswith(".gz") and size != int(row["size_bytes"]):
            raise ReleasePackageIntakeError(
                "source_size_mismatch", "Hashless source size does not match its manifest row"
            )
        return size, content_hash

    def _freeze_job_items(
        self,
        job: dict[str, Any],
        rows: dict[str, list[dict[str, Any]]],
        names: list[str],
        optional_names: frozenset[str],
    ) -> tuple[list[dict[str, Any]], tuple[str, str] | None]:
        node_names = _node_names(job["workflow_snapshot_json"])
        items: list[dict[str, Any]] = []
        missing: list[str] = []
        for name in names:
            matches = rows.get(name, [])
            if len(matches) > 1:
                return [], (
                    "ambiguous_artifact",
                    f"Artifact {name!r} has multiple node identities; refusing latest-row fallback",
                )
            node_candidates = node_names.get(name, [])
            if len(node_candidates) > 1:
                return [], (
                    "ambiguous_artifact",
                    f"Artifact {name!r} is declared by multiple frozen nodes",
                )
            if matches:
                row = matches[0]
                storage_key = str(row["storage_key"])
                source_size, source_hash = self._remote_identity(row)
                node_key = str(row["node_key"])
                version = _artifact_version(storage_key)
            elif node_candidates or name in WORKSPACE_PACKAGE_FILES:
                try:
                    with _open_local_artifact(
                        job["job_snapshot"], self.settings.jobs_dir, name
                    ) as stream:
                        source_size, source_hash = _hash_stream(stream)
                except FileNotFoundError:
                    if name not in optional_names:
                        missing.append(name)
                    continue
                node_key = node_candidates[0] if node_candidates else ""
                version = storage_key = ""
            elif job["workflow_snapshot_json"]:
                missing.append(name)
                continue
            else:
                return [], (
                    "workflow_revision_unavailable",
                    f"Frozen workflow revision cannot resolve local artifact {name!r}",
                )
            items.append(
                self._item(
                    job,
                    name=name,
                    node_key=node_key,
                    version=version,
                    storage_key=storage_key,
                    source_size=source_size,
                    source_hash=source_hash,
                )
            )
        if missing:
            return [], ("artifact_missing", "Required artifacts are missing: " + ", ".join(missing))
        return items, None

    @staticmethod
    def _item(
        job: dict[str, Any],
        *,
        name: str,
        node_key: str,
        version: str,
        storage_key: str,
        source_size: int,
        source_hash: str,
    ) -> dict[str, Any]:
        return {
            "package_job_id": job["id"],
            "job_id": job["job_id"],
            "workflow_revision_id": job["workflow_revision_id"],
            "node_key": node_key,
            "artifact_name": name,
            "artifact_version": version,
            "entry_path": f"{job['job_id']}/{name}",
            "source_storage_key": storage_key,
            "source_size_bytes": source_size,
            "source_content_hash": source_hash,
        }
