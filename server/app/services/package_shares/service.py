"""Synchronous intent → verified copy → atomic package-share publication."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from server.app.jobs.queries.package_shares import PackageShareQueries
from server.app.services.job_errors import (
    ConflictError,
    InvalidOperationError,
    JobServiceError,
    NotFoundError,
)
from server.app.services.material_copy_publish import (
    copy_material_objects,
    release_material_copy_intents,
)
from server.app.services.package_shares.plan import (
    build_share_plan,
    request_fingerprint,
    validate_bundle_fanout,
)
from server.app.services.package_shares.records import (
    provenance_record,
    safe_failure_detail,
    share_record,
)
from server.app.storage import ObjectStorage

logger = logging.getLogger(__name__)


class PackageShareStorageUnavailableError(JobServiceError):
    pass


class PackageShareCopyError(JobServiceError):
    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"Package share copy failed ({code}): {detail}")


class PackageSharesService:
    def __init__(
        self,
        job_db: Any,
        storage: ObjectStorage | None = None,
        *,
        storage_provider: Callable[[], ObjectStorage | None] | None = None,
        records: Any = None,
    ) -> None:
        self._job_db = job_db
        self._queries = PackageShareQueries(job_db)
        self._storage, self._records = storage, records
        self._storage_provider = storage_provider

    def _require_storage(self) -> ObjectStorage:
        storage = self._storage_provider() if self._storage_provider else self._storage
        if storage is None:
            raise PackageShareStorageUnavailableError(
                "Package sharing requires configured material object storage"
            )
        return storage

    def share(
        self,
        source_workspace_id: str,
        source_package_id: int,
        *,
        target_workspace_id: str,
        idempotency_key: str,
        created_by: str,
    ) -> dict[str, Any]:
        idempotency_key = idempotency_key.strip()
        if not idempotency_key:
            raise InvalidOperationError("idempotency_key is required")
        if source_workspace_id == target_workspace_id:
            raise InvalidOperationError("Package share target must be another workspace")
        existing = self._queries.get_by_key(source_workspace_id, idempotency_key)
        if existing is not None and existing["status"] == "ready":
            fingerprint = request_fingerprint(
                source_workspace_id=source_workspace_id,
                source_package_id=source_package_id,
                package_manifest_hash=str(existing["package_manifest_hash"]),
                target_workspace_id=target_workspace_id,
                created_by=created_by,
            )
            if str(existing["request_hash"]) != fingerprint:
                raise ConflictError("idempotency_key was already used for a different share")
            return share_record(existing)
        storage = self._require_storage()
        package, source_items = self._queries.load_source_package(
            source_workspace_id, source_package_id
        )
        if self._records is not None:
            package = self._records.reconcile(package)
        validate_bundle_fanout(source_items)
        fingerprint = request_fingerprint(
            source_workspace_id=source_workspace_id,
            source_package_id=source_package_id,
            package_manifest_hash=str(package["package_manifest_hash"]),
            target_workspace_id=target_workspace_id,
            created_by=created_by,
        )
        if existing is not None and str(existing["request_hash"]) != fingerprint:
            raise ConflictError("idempotency_key was already used for a different share")
        expected_generation = int(existing["generation"]) if existing is not None else 0
        generation = expected_generation + 1
        share_id = str(existing["id"]) if existing is not None else uuid.uuid4().hex
        target_rows = self._queries.find_ready_materials(
            target_workspace_id,
            sorted({str(item["content_hash"]) for item in source_items}),
        )
        reuse = {digest: str(row["id"]) for digest, row in target_rows.items()}
        source_etags = self._source_etags(storage, source_items, reuse)
        plan = build_share_plan(
            package=package,
            source_items=source_items,
            target_workspace_id=target_workspace_id,
            idempotency_key=idempotency_key,
            created_by=created_by,
            share_id=share_id,
            generation=generation,
            reuse=reuse,
            source_etags=source_etags,
        )
        claim_token = uuid.uuid4().hex
        claimed, owned, previous_keys = self._queries.claim(
            plan, expected_generation=expected_generation, claim_token=claim_token
        )
        if not owned:
            return share_record(claimed)
        if previous_keys:
            release_material_copy_intents(
                self._job_db,
                storage,
                target_workspace_id,
                [{"storage_key": key} for key in previous_keys],
            )
        try:
            result = copy_material_objects(storage, plan.intents, plan.copy_specs, plan.payloads)
            if not result.ok:
                failure = result.failure
                if failure is None:  # pragma: no cover - result contract guard
                    raise RuntimeError("verified copy returned not-ok without a failure")
                safe_detail = safe_failure_detail(str(failure.code))
                if failure.cleanup_failures:
                    safe_detail += f"; cleanup failures: {len(failure.cleanup_failures)}"
                self._record_failure(
                    share_id,
                    generation,
                    claim_token,
                    str(failure.code),
                    failure.detail,
                    safe_detail=safe_detail,
                )
                raise PackageShareCopyError(str(failure.code), safe_detail)
            self._check_copies(plan, result.copies)
            published = self._queries.publish(plan, claim_token=claim_token)
            if published is None:
                raise ConflictError("Package share publication was superseded; retry")
            return share_record(published)
        except PackageShareCopyError:
            raise
        except Exception as exc:
            # #204 broad-except audit: publication spans the DB driver and its
            # commit-acknowledgement surface. Record failure only if the guarded
            # row is still copying, then preserve the original exception.
            self._record_failure(
                share_id,
                generation,
                claim_token,
                "publication_failed",
                f"{type(exc).__name__}: {exc}",
            )
            raise
        finally:
            release_material_copy_intents(self._job_db, storage, target_workspace_id, plan.intents)

    @staticmethod
    def _check_copies(plan: Any, copies: tuple[Any, ...]) -> None:
        expected = {
            str(intent["storage_key"]): (
                str(intent["content_hash"]),
                int(intent["size_bytes"]),
            )
            for intent in plan.intents
        }
        actual = {
            str(copy.destination_key): (str(copy.sha256), int(copy.size_bytes)) for copy in copies
        }
        if len(copies) != len(plan.intents) or actual != expected:
            raise ConflictError("Verified material copies do not match the share intents")

    def _source_etags(
        self,
        storage: ObjectStorage,
        source_items: list[dict[str, Any]],
        reuse: dict[str, str],
    ) -> dict[str, str]:
        etags: dict[str, str] = {}
        seen: set[str] = set()
        for item in source_items:
            digest = str(item["content_hash"])
            if digest in seen or digest in reuse:
                continue
            seen.add(digest)
            key = str(item["storage_key"])
            try:
                head = storage.head_object(key)
            except (ClientError, BotoCoreError, OSError) as exc:
                raise PackageShareCopyError(
                    "source_missing", f"source HEAD failed with {type(exc).__name__}"
                ) from exc
            if head is None:
                raise PackageShareCopyError("source_missing", "Package raw snapshot is missing")
            if not head.etag:
                raise PackageShareCopyError(
                    "source_precondition_failed", "Package raw snapshot has no source ETag"
                )
            if int(head.size_bytes) != int(item["size_bytes"]):
                raise PackageShareCopyError(
                    "source_size_mismatch", "Package raw snapshot size differs from its frozen item"
                )
            etags[str(item["id"])] = str(head.etag)
        return etags

    def _record_failure(
        self, share_id, generation, claim_token, code, detail, safe_detail=None
    ) -> str:
        public_detail = safe_detail or safe_failure_detail(code)
        logger.warning("Package share %s failed (%s): %s", share_id, code, detail)
        try:
            self._queries.mark_failed(share_id, generation, claim_token, code, public_detail)
        except Exception:
            # #204 broad-except audit: DB failure/commit loss must not mask the
            # original copy/publication result. The claim expires for an explicit retry.
            logger.exception("Cannot record package share failure for %s", share_id)
        return public_detail

    def get(
        self, source_workspace_id: str, source_package_id: int, share_id: str
    ) -> dict[str, Any]:
        row = self._queries.get(source_workspace_id, source_package_id, share_id)
        if row is None:
            raise NotFoundError("Package share not found")
        return share_record(row)

    def provenance(self, target_workspace_id: str, material_id: str) -> list[dict[str, Any]]:
        return [
            provenance_record(row)
            for row in self._queries.provenance(target_workspace_id, material_id)
        ]
