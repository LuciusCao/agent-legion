"""Package-owned raw snapshots and reproducible ZIP caches (#120)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import zipfile
from pathlib import Path
from typing import Any, BinaryIO

from botocore.exceptions import BotoCoreError, ClientError

from server.app.db.rowmap import iso_optional
from server.app.jobs.queries.object_reference_roots import (
    OBJECT_REFERENCE_ROOTS,
    ObjectReferenceRoots,
)
from server.app.services.job_artifact_gzip import is_gzip_key
from server.app.services.release_package_intake import _open_local_artifact

logger = logging.getLogger(__name__)


class ReleasePackageObjectError(Exception):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(message)


class ReleasePackageZipJobError(ReleasePackageObjectError):
    def __init__(self, job_id: str, reason_code: str, message: str) -> None:
        self.job_id = job_id
        super().__init__(reason_code, message)


def _hash_to_file(stream: BinaryIO, destination: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with destination.open("wb") as output:
        while chunk := stream.read(1 << 20):
            size += len(chunk)
            digest.update(chunk)
            output.write(chunk)
    return size, digest.hexdigest()


def _hash_stream(stream: BinaryIO) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    while chunk := stream.read(1 << 20):
        size += len(chunk)
        digest.update(chunk)
    return size, digest.hexdigest()


def package_manifest_document(
    package: dict[str, Any], jobs: list[dict[str, Any]], items: list[dict[str, Any]]
) -> dict[str, Any]:
    by_job: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        by_job.setdefault(str(item["job_id"]), []).append(
            {
                "package_id": int(package["id"]),
                "job_id": str(item["job_id"]),
                "workflow_revision_id": str(item["workflow_revision_id"]),
                "node_key": str(item["node_key"]),
                "artifact_name": str(item["artifact_name"]),
                "artifact_version": str(item["artifact_version"]),
                "content_hash": str(item["content_hash"]),
                "size_bytes": int(item["size_bytes"]),
                "entry_path": str(item["entry_path"]),
            }
        )
    return {
        "format": "agent-legion-release-package-v1",
        "package_id": int(package["id"]),
        "workspace_id": str(package["workspace_id"]),
        "release_manifest_revision": int(package["release_manifest_revision"]),
        "release_manifest_hash": str(package["release_manifest_hash"]),
        "created_by": str(package["created_by"]),
        "created_at": iso_optional(package["created_at"]),
        "jobs": [
            {
                "job_id": str(job["job_id"]),
                "workflow_revision_id": str(job["workflow_revision_id"]),
                "workflow_definition_hash": str(job["workflow_definition_hash"]),
                "status": str(job["status"]),
                "reason_code": job.get("reason_code"),
                "message": job.get("message"),
                "items": by_job.get(str(job["job_id"]), []),
            }
            for job in jobs
        ],
    }


def package_manifest_hash(document: dict[str, Any]) -> str:
    canonical = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ReleasePackageObjectService:
    def __init__(self, settings: Any, object_store: Any = None) -> None:
        self.settings = settings
        self.object_store = object_store

    @property
    def storage(self) -> Any:
        storage = getattr(self.object_store, "storage", self.object_store)
        if storage is None or getattr(self.object_store, "enabled", True) is False:
            raise ReleasePackageObjectError(
                "storage_unavailable", "Immutable release packages require object storage"
            )
        return storage

    def _staging_path(self) -> Path:
        directory = self.settings.packages_dir / ".release-staging"
        directory.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix="item-", dir=directory)
        os.close(descriptor)
        return Path(name)

    def _expected(
        self, item: dict[str, Any], actual_size: int, actual_hash: str
    ) -> tuple[int, str]:
        source_key = str(item["source_storage_key"])
        expected_size = item.get("size_bytes")
        if expected_size is None and (not source_key or not is_gzip_key(source_key)):
            expected_size = int(item["source_size_bytes"])
        expected_hash = str(item.get("content_hash") or item["source_content_hash"])
        if expected_size is not None and actual_size != int(expected_size):
            raise ReleasePackageObjectError(
                "source_size_mismatch",
                f"Raw size {actual_size} does not match frozen size {expected_size}",
            )
        if expected_hash and actual_hash != expected_hash:
            raise ReleasePackageObjectError(
                "source_hash_mismatch", "Raw content hash does not match the frozen artifact"
            )
        return actual_size, actual_hash

    def _stage(self, stream: BinaryIO, item: dict[str, Any]) -> tuple[Path, int, str]:
        path = self._staging_path()
        try:
            with stream:
                size, content_hash = _hash_to_file(stream, path)
            self._expected(item, size, content_hash)
            return path, size, content_hash
        except BaseException:
            # #204 broad-except audit: staging cleanup must run for storage, gzip,
            # filesystem and process-control exits alike; the original exception is
            # always re-raised, so this adds no failure swallowing or result fallback.
            path.unlink(missing_ok=True)
            raise

    def _stage_remote(self, item: dict[str, Any]) -> tuple[Path, int, str]:
        try:
            stream = self.object_store.open_stream({"storage_key": str(item["source_storage_key"])})
        except (ClientError, BotoCoreError, OSError, KeyError) as exc:
            raise ReleasePackageObjectError(
                "source_version_unavailable", "Frozen source object is unavailable"
            ) from exc
        return self._stage(stream, item)

    def _stage_local(
        self, item: dict[str, Any], job_snapshot: dict[str, Any]
    ) -> tuple[Path, int, str]:
        try:
            with _open_local_artifact(
                job_snapshot, self.settings.jobs_dir, str(item["artifact_name"])
            ) as stream:
                return self._stage(stream, item)
        except (OSError, ValueError) as exc:
            raise ReleasePackageObjectError(
                "source_version_unavailable", "Frozen local artifact is unavailable"
            ) from exc

    def _stage_source(
        self, item: dict[str, Any], job_snapshot: dict[str, Any]
    ) -> tuple[Path, int, str]:
        if not item["source_storage_key"]:
            return self._stage_local(item, job_snapshot)
        try:
            return self._stage_remote(item)
        except ReleasePackageObjectError as remote_error:
            if not item["source_content_hash"]:
                raise
            try:
                return self._stage_local(item, job_snapshot)
            except ReleasePackageObjectError:
                raise remote_error from None

    def _read_target(self, item: dict[str, Any]) -> tuple[int, str]:
        try:
            stream = self.storage.open_stream(str(item["storage_key"]))
        except (ClientError, BotoCoreError, OSError, KeyError) as exc:
            raise ReleasePackageObjectError(
                "snapshot_missing", "Package-owned raw snapshot is missing"
            ) from exc
        try:
            with stream:
                size, content_hash = _hash_stream(stream)
            return self._expected(item, size, content_hash)
        except (ClientError, BotoCoreError, OSError, EOFError) as exc:
            raise ReleasePackageObjectError(
                "snapshot_read_failed", "Package-owned raw snapshot could not be read"
            ) from exc

    def ensure_snapshot(
        self, item: dict[str, Any], job_snapshot: dict[str, Any]
    ) -> tuple[int, str]:
        """Verify or populate the copy while the builder holds the package snapshot lock."""
        try:
            head = self.storage.head_object(str(item["storage_key"]))
        except (ClientError, BotoCoreError, OSError) as exc:
            raise ReleasePackageObjectError(
                "snapshot_read_failed", "Package snapshot HEAD failed"
            ) from exc
        if head is not None:
            return self._read_target(item)
        staged: Path | None = None
        try:
            staged, size, content_hash = self._stage_source(item, job_snapshot)
            with staged.open("rb") as stream:
                self.storage.put_stream(str(item["storage_key"]), stream, size)
            actual_size, actual_hash = self._read_target(item)
            if (actual_size, actual_hash) != (size, content_hash):
                raise ReleasePackageObjectError(
                    "snapshot_hash_mismatch", "Uploaded package snapshot failed raw verification"
                )
            return actual_size, actual_hash
        except ReleasePackageObjectError:
            self._delete_quietly([str(item["storage_key"])])
            raise
        except (ClientError, BotoCoreError, OSError, EOFError) as exc:
            self._delete_quietly([str(item["storage_key"])])
            raise ReleasePackageObjectError(
                "snapshot_write_failed",
                f"Package-owned raw snapshot could not be stored: {type(exc).__name__}: {exc}",
            ) from exc
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)

    def verify_ready_snapshot(self, item: dict[str, Any]) -> None:
        self._read_target(item)

    def _delete_quietly(self, keys: list[str]) -> None:
        storage = getattr(self.object_store, "storage", self.object_store)
        if storage is None:
            return
        for key in keys:
            try:
                storage.delete_object(key)
            except Exception:
                # #204 broad-except audit: post-intent cleanup is best-effort for the
                # full storage SDK/fake failure surface; residue remains referenced by
                # the failed item until package deletion, then age-gated GC reclaims it.
                logger.warning("release package snapshot cleanup failed for %s", key, exc_info=True)

    def delete_package_objects(self, keys: list[str]) -> None:
        """Remove owner targets unless a temporary derived copy still reads them."""
        connect_source = getattr(self.object_store, "database_dsn", None)
        if connect_source is None:
            self._delete_quietly(keys)
            return
        try:
            temporary_roots = tuple(
                root for root in OBJECT_REFERENCE_ROOTS if root.lifetime == "temporary"
            )
            referenced = ObjectReferenceRoots(connect_source, roots=temporary_roots).existing(keys)
        except Exception:
            # #204 broad-except audit: package rows are already deleted when this
            # post-commit cleanup runs. DB/probe failures must not fail that business
            # deletion; withholding every key leaves recoverable orphans for later GC.
            logger.warning("package reference revalidation failed; removal deferred", exc_info=True)
            return
        self._delete_quietly([key for key in keys if key not in referenced])

    def write_zip(
        self,
        destination: Path,
        document: dict[str, Any],
        jobs: list[dict[str, Any]],
        items: list[dict[str, Any]],
    ) -> int:
        """Rebuild the disposable ZIP solely from package-owned raw snapshots."""
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        by_job: dict[str, list[dict[str, Any]]] = {}
        for item in items:
            by_job.setdefault(str(item["job_id"]), []).append(item)
        try:
            with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
                manifest_info = zipfile.ZipInfo("manifest.json", (1980, 1, 1, 0, 0, 0))
                manifest_info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(
                    manifest_info,
                    json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2),
                )
                for job in jobs:
                    if job["status"] != "succeeded":
                        continue
                    try:
                        for item in by_job.get(str(job["job_id"]), []):
                            info = zipfile.ZipInfo(str(item["entry_path"]), (1980, 1, 1, 0, 0, 0))
                            info.compress_type = zipfile.ZIP_DEFLATED
                            info.external_attr = 0o600 << 16
                            with (
                                self.storage.open_stream(str(item["storage_key"])) as source,
                                archive.open(info, "w", force_zip64=True) as target,
                            ):
                                digest = hashlib.sha256()
                                size = 0
                                while chunk := source.read(1 << 20):
                                    size += len(chunk)
                                    digest.update(chunk)
                                    target.write(chunk)
                            if size != int(item["size_bytes"]) or digest.hexdigest() != str(
                                item["content_hash"]
                            ):
                                raise ReleasePackageObjectError(
                                    "snapshot_hash_mismatch", "Snapshot changed during ZIP rebuild"
                                )
                    except (
                        ClientError,
                        BotoCoreError,
                        OSError,
                        KeyError,
                        ReleasePackageObjectError,
                    ) as exc:
                        reason = (
                            exc.reason_code
                            if isinstance(exc, ReleasePackageObjectError)
                            else "snapshot_read_failed"
                        )
                        raise ReleasePackageZipJobError(
                            str(job["job_id"]), reason, f"ZIP snapshot read failed: {exc}"
                        ) from exc
            os.replace(temporary, destination)
            return destination.stat().st_size
        finally:
            temporary.unlink(missing_ok=True)
