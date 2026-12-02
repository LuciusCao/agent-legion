"""Replay-safe release-package job building and terminal publication (#120)."""

from __future__ import annotations

import json
import uuid
from typing import Any, cast

from server.app.services.job_errors import ConflictError, NotFoundError
from server.app.services.release_package_file_locks import release_package_file_lock
from server.app.services.release_package_objects import (
    ReleasePackageObjectError,
    ReleasePackageObjectService,
    ReleasePackageZipJobError,
    package_manifest_document,
    package_manifest_hash,
)
from server.app.storage_paths import make_data_relative

_TERMINAL = frozenset({"ready", "ready_with_failures", "failed", "cancelled"})


class ReleasePackageBuildSuperseded(ConflictError):
    pass


def package_output(package: dict[str, Any]) -> dict[str, Any]:
    ready = package.get("status") in {"ready", "ready_with_failures"}
    filename = f"release-package-{package['id']}.zip" if ready else None
    return {
        "package_id": int(package["id"]),
        "package_status": str(package["status"]),
        "package_manifest_hash": str(package["package_manifest_hash"] or "") or None,
        "package_filename": filename,
        "download_url": (
            f"/api/workspaces/{package['workspace_id']}/packages/{package['id']}/download"
            if ready
            else None
        ),
    }


def job_result(job: dict[str, Any]) -> dict[str, Any]:
    status = str(job["status"])
    return {
        "job_id": str(job["job_id"]),
        "status": "succeeded" if status == "succeeded" else "failed",
        "reason_code": job.get("reason_code")
        or (None if status == "succeeded" else "build_in_progress"),
        "message": job.get("message")
        or (None if status in {"succeeded", "failed"} else "Package job has not finished building"),
    }


class ReleasePackageBuildService:
    def __init__(self, job_db: Any, settings: Any, objects: ReleasePackageObjectService) -> None:
        self.job_db = job_db
        self.settings = settings
        self.objects = objects

    def _package(self, workspace_id: str, package_id: int) -> dict[str, Any]:
        package = self.job_db.get_workspace_package(workspace_id, package_id)
        if package is None or package.get("kind") != "immutable":
            raise NotFoundError("Immutable package not found")
        return cast(dict[str, Any], package)

    def build(self, workspace_id: str, package_id: int) -> dict[str, Any]:
        package = self._package(workspace_id, package_id)
        if package["status"] in _TERMINAL:
            return package
        token = uuid.uuid4().hex
        claimed = self.job_db.claim_release_package_build(package_id, token)
        if claimed is None:
            raise ReleasePackageBuildSuperseded(
                "Package is already building or no longer buildable"
            )
        try:
            self._build_jobs(workspace_id, package_id, token)
            return self._finalize_claimed(claimed, token)
        finally:
            self.job_db.release_release_package_build(package_id, token)

    def build_chunk(
        self, workspace_id: str, package_id: int, job_ids: list[str]
    ) -> list[dict[str, Any]]:
        package = self._package(workspace_id, package_id)
        if package["status"] == "cancelled":
            raise ReleasePackageBuildSuperseded("Package creation was cancelled")
        if package["status"] in _TERMINAL:
            jobs = self.job_db.list_release_package_jobs(package_id)
            by_id = {str(job["job_id"]): job for job in jobs}
            return [job_result(by_id[job_id]) for job_id in job_ids]
        token = uuid.uuid4().hex
        claimed = self.job_db.claim_release_package_build(package_id, token)
        if claimed is None:
            raise ReleasePackageBuildSuperseded(
                "Package is already building or no longer buildable"
            )
        try:
            return self._build_jobs(workspace_id, package_id, token, job_ids)
        finally:
            self.job_db.release_release_package_build(package_id, token)

    def finalize(self, workspace_id: str, package_id: int) -> dict[str, Any]:
        package = self._package(workspace_id, package_id)
        if package["status"] in _TERMINAL:
            return package
        token = uuid.uuid4().hex
        claimed = self.job_db.claim_release_package_build(package_id, token)
        if claimed is None:
            raise ReleasePackageBuildSuperseded(
                "Package is already building or no longer buildable"
            )
        try:
            return self._finalize_claimed(claimed, token)
        finally:
            self.job_db.release_release_package_build(package_id, token)

    def _zip_path(self, workspace_id: str, package_id: int) -> Any:
        filename = f"release-package-{package_id}.zip"
        return self.settings.packages_dir / f"workspace-{workspace_id}" / filename

    def package_lock(self, workspace_id: str, package_id: int) -> Any:
        return release_package_file_lock(self.settings.packages_dir, workspace_id, package_id)

    def _discard_zip_unlocked(self, workspace_id: str, package_id: int) -> None:
        self._zip_path(workspace_id, package_id).unlink(missing_ok=True)

    def cancel(self, workspace_id: str, package_id: int) -> None:
        with self.package_lock(workspace_id, package_id):
            self._package(workspace_id, package_id)
            self.job_db.cancel_release_package(package_id)
            self._discard_zip_unlocked(workspace_id, package_id)

    def fail(self, workspace_id: str, package_id: int, message: str) -> None:
        with self.package_lock(workspace_id, package_id):
            self.job_db.fail_release_package(package_id, message)
            self._discard_zip_unlocked(workspace_id, package_id)

    def rebuild_download(self, workspace_id: str, package_id: int) -> Any:
        with self.package_lock(workspace_id, package_id):
            package = self._package(workspace_id, package_id)
            if package["status"] not in {"ready", "ready_with_failures"}:
                raise ConflictError("Package is not ready for download")
            jobs = self.job_db.list_release_package_jobs(package_id)
            items = self.job_db.list_release_package_items(package_id, ready_only=True)
            document = package_manifest_document(package, jobs, items)
            if package_manifest_hash(document) != str(package["package_manifest_hash"]):
                raise ConflictError("Package manifest hash does not match its frozen items")
            destination = self._zip_path(workspace_id, package_id)
            self.objects.write_zip(destination, document, jobs, items)
            current = self._package(workspace_id, package_id)
            if current["status"] not in {"ready", "ready_with_failures"}:
                raise ConflictError("Package is not ready for download")
            return destination

    def _build_jobs(
        self, workspace_id: str, package_id: int, token: str, job_ids: list[str] | None = None
    ) -> list[dict[str, Any]]:
        """Serialize snapshot I/O and cleanup; a stale claimant waits for key ownership."""
        jobs = self.job_db.list_release_package_jobs(package_id)
        selected = set(job_ids) if job_ids is not None else None
        jobs = [job for job in jobs if selected is None or str(job["job_id"]) in selected]
        results: list[dict[str, Any]] = []
        for job in jobs:
            with self.package_lock(workspace_id, package_id):
                results.append(self._build_job(job, token))
            if not self.job_db.heartbeat_release_package_build(package_id, token):
                raise ReleasePackageBuildSuperseded("Package build was cancelled or superseded")
        if job_ids is not None and len(results) != len(set(job_ids)):
            raise ValueError("package operation selection is not part of the frozen package")
        return results

    def _build_job(self, job: dict[str, Any], token: str) -> dict[str, Any]:
        if job["status"] in {"succeeded", "failed"}:
            return job_result(job)
        started = self.job_db.start_release_package_job(str(job["id"]), token)
        if started is None:
            raise ReleasePackageBuildSuperseded("Package job build was cancelled or superseded")
        items = self.job_db.list_release_package_job_items(str(job["id"]))
        if not items:
            failed = self.job_db.fail_release_package_job(
                str(job["id"]),
                token,
                reason_code="artifact_missing",
                message="Frozen job has no release items",
            )
            return job_result(failed or started)
        job_snapshot = json.loads(str(job["job_snapshot_json"] or "{}"))
        try:
            for item in items:
                if item["status"] == "ready":
                    self.objects.verify_ready_snapshot(item)
                    continue
                if item["status"] != "pending":
                    raise ReleasePackageObjectError(
                        "snapshot_unavailable", "Frozen item is not buildable"
                    )
                size, content_hash = self.objects.ensure_snapshot(item, job_snapshot)
                ready = self.job_db.mark_release_package_item_ready(
                    str(item["id"]), token, content_hash=content_hash, size_bytes=size
                )
                if ready is None or str(ready["content_hash"]) != content_hash:
                    raise ReleasePackageBuildSuperseded(
                        "Package item build was cancelled or superseded"
                    )
            succeeded = self.job_db.succeed_release_package_job(str(job["id"]), token)
            if succeeded is None:
                raise ReleasePackageBuildSuperseded(
                    "Package job completion was cancelled or superseded"
                )
            return job_result(succeeded)
        except ReleasePackageObjectError as exc:
            failed = self.job_db.fail_release_package_job(
                str(job["id"]),
                token,
                reason_code=exc.reason_code,
                message=str(exc),
            )
            if failed is None:
                raise ReleasePackageBuildSuperseded(
                    "Package job failure could not be recorded"
                ) from exc
            self.objects.delete_package_objects([str(item["storage_key"]) for item in items])
            return job_result(failed)

    def _finalize_claimed(self, package: dict[str, Any], token: str) -> dict[str, Any]:
        package_id = int(package["id"])
        workspace_id = str(package["workspace_id"])
        with self.package_lock(workspace_id, package_id):
            current = self._package(workspace_id, package_id)
            if current["status"] != "building" or current["build_token"] != token:
                raise ReleasePackageBuildSuperseded("Package finalization was superseded")
            while True:
                jobs = self.job_db.list_release_package_jobs(package_id)
                if any(job["status"] in {"pending", "building"} for job in jobs):
                    raise ConflictError("Package still has unprocessed jobs")
                succeeded = sum(job["status"] == "succeeded" for job in jobs)
                failed = sum(job["status"] != "succeeded" for job in jobs)
                if succeeded == 0:
                    finalized = self.job_db.finalize_release_package(
                        package_id,
                        token,
                        status="failed",
                        package_manifest_hash="",
                        path="",
                        size_bytes=0,
                        succeeded_count=0,
                        failed_count=failed,
                        error_message="No complete job was packaged successfully",
                    )
                    if finalized is None:
                        raise ReleasePackageBuildSuperseded("Package finalization was superseded")
                    return cast(dict[str, Any], finalized)
                items = self.job_db.list_release_package_items(package_id, ready_only=True)
                document = package_manifest_document(package, jobs, items)
                manifest_hash = package_manifest_hash(document)
                destination = self._zip_path(str(package["workspace_id"]), package_id)
                try:
                    size = self.objects.write_zip(destination, document, jobs, items)
                except ReleasePackageZipJobError as exc:
                    job = next(job for job in jobs if str(job["job_id"]) == exc.job_id)
                    failed_job = self.job_db.fail_release_package_job(
                        str(job["id"]),
                        token,
                        reason_code=exc.reason_code,
                        message=str(exc),
                        require_building=False,
                    )
                    if failed_job is None:
                        raise ReleasePackageBuildSuperseded(
                            "Package ZIP failure could not be recorded"
                        ) from exc
                    self.objects.delete_package_objects(
                        [
                            str(item["storage_key"])
                            for item in items
                            if str(item["job_id"]) == exc.job_id
                        ]
                    )
                    destination.unlink(missing_ok=True)
                    continue
                current = self._package(workspace_id, package_id)
                if current["status"] != "building" or current["build_token"] != token:
                    raise ReleasePackageBuildSuperseded("Package finalization was superseded")
                try:
                    finalized = self.job_db.finalize_release_package(
                        package_id,
                        token,
                        status="ready_with_failures" if failed else "ready",
                        package_manifest_hash=manifest_hash,
                        path=make_data_relative(destination, self.settings.data_dir),
                        size_bytes=size,
                        succeeded_count=succeeded,
                        failed_count=failed,
                    )
                except Exception:
                    # #204 broad-except audit: ordinary DB failures remove only this
                    # locked attempt's pre-final ZIP; hard crashes use locked lifecycle cleanup.
                    destination.unlink(missing_ok=True)
                    raise
                if finalized is None:
                    destination.unlink(missing_ok=True)
                    raise ReleasePackageBuildSuperseded("Package finalization was cancelled")
                self.job_db.set_jobs_packed(
                    [str(j["job_id"]) for j in jobs if j["status"] == "succeeded"], packed=1
                )
                return cast(dict[str, Any], finalized)
