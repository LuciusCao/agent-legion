"""Object-side half of server-side material copies (#1548).

Callers stage ordinary uploading material intents before invoking this module.
Verified S3 copies and small server-generated JSON writes then happen outside
DB transactions. The caller publishes rows and its own adjunct records in one
transaction, and always runs ``release_material_copy_intents`` afterwards.
"""

from __future__ import annotations

import logging
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from server.app.db.dialect import ConnectSource
from server.app.jobs.queries.material_intent import release_material_intents
from server.app.services.job_errors import ConflictError
from server.app.services.material_object_publish import put_material_object
from server.app.services.verified_object_copy import (
    ObjectCopyCleanupFailure,
    ObjectCopySpec,
    VerifiedObjectCopy,
    VerifiedObjectCopyFailure,
    VerifiedObjectCopyResult,
    copy_objects_verified,
)
from server.app.storage import ObjectStorage

logger = logging.getLogger(__name__)


def _cleanup(storage: ObjectStorage, keys: list[str]) -> tuple[ObjectCopyCleanupFailure, ...]:
    failures: list[ObjectCopyCleanupFailure] = []
    for key in reversed(keys):
        try:
            storage.delete_object(key)
        except Exception as exc:
            # #204 broad-except audit: every possibly-written destination needs a
            # best-effort delete; failures are returned without masking the cause.
            failures.append(ObjectCopyCleanupFailure(key, f"{type(exc).__name__}: {exc}"))
    return tuple(failures)


def _failure(
    intent: dict[str, Any],
    index: int,
    source_key: str,
    code: str,
    detail: str,
    cleanup: tuple[ObjectCopyCleanupFailure, ...] = (),
) -> VerifiedObjectCopyFailure:
    return VerifiedObjectCopyFailure(
        code=code,  # type: ignore[arg-type]
        copy_index=index,
        source_key=source_key,
        destination_key=str(intent["storage_key"]),
        detail=detail,
        cleanup_failures=cleanup,
    )


def copy_material_objects(
    storage: ObjectStorage,
    intents: list[dict[str, Any]],
    copy_specs: list[ObjectCopySpec],
    payloads: dict[str, tuple[bytes, str]],
) -> VerifiedObjectCopyResult:
    """Copy/write every owned intent or compensate all destinations attempted.

    ``payloads`` maps destination keys to ``(bytes, content_type)`` for JSON
    manifests. Artifact copies use the verified-copy primitive unchanged.
    """
    copied = copy_objects_verified(storage, copy_specs)
    if not copied.ok:
        return copied
    by_key = {item.destination_key: item for item in copied.copies}
    sources = {spec.destination_key: spec.source_key for spec in copy_specs}
    verified: list[VerifiedObjectCopy] = []
    for index, intent in enumerate(intents):
        key = str(intent["storage_key"])
        source_key = sources.get(key, "")
        if key in by_key:
            intent["object_etag"] = by_key[key].object_etag
            verified.append(by_key[key])
            continue
        if key not in payloads:
            return VerifiedObjectCopyResult(
                failure=_failure(
                    intent, index, source_key, "invalid_request", "destination has no source"
                )
            )
        payload, content_type = payloads[key]
        try:
            head = put_material_object(storage, key, payload, content_type)
            if head.size_bytes != int(intent["size_bytes"]):
                failure = _failure(
                    intent,
                    index,
                    source_key,
                    "destination_size_mismatch",
                    "destination HEAD size does not match the staged material",
                )
            else:
                intent["object_etag"] = head.etag
                verified.append(
                    VerifiedObjectCopy(
                        source_key=source_key,
                        destination_key=key,
                        object_etag=head.etag,
                        size_bytes=head.size_bytes,
                        sha256=str(intent["content_hash"]),
                    )
                )
                continue
        except BaseException as exc:
            # #204 broad-except audit: process-control exits compensate every
            # destination then re-raise; ordinary storage failures become a result.
            if not isinstance(exc, Exception):
                _cleanup(storage, [str(item["storage_key"]) for item in intents])
                raise
            failure = _failure(
                intent,
                index,
                source_key,
                "verification_failed",
                f"material write failed with {type(exc).__name__}: {exc}",
            )
        cleanup = _cleanup(storage, [str(item["storage_key"]) for item in intents])
        return VerifiedObjectCopyResult(
            failure=VerifiedObjectCopyFailure(
                code=failure.code,
                copy_index=failure.copy_index,
                source_key=failure.source_key,
                destination_key=failure.destination_key,
                detail=failure.detail,
                cleanup_failures=cleanup,
            )
        )
    return VerifiedObjectCopyResult(copies=tuple(verified))


def check_material_copies(intents: list[dict[str, Any]], copies: tuple[Any, ...]) -> None:
    expected = {
        str(intent["storage_key"]): (
            str(intent["content_hash"]),
            int(intent["size_bytes"]),
        )
        for intent in intents
    }
    actual = {
        str(copy.destination_key): (str(copy.sha256), int(copy.size_bytes)) for copy in copies
    }
    if len(copies) != len(intents) or actual != expected:
        raise ConflictError("Verified material copies do not match the share intents")


def release_material_copy_intents(
    connect_source: ConnectSource,
    storage: ObjectStorage,
    workspace_id: str,
    intents: list[dict[str, Any]],
) -> None:
    """Release remaining intents and remove only currently unreferenced keys."""
    keys = [str(intent["storage_key"]) for intent in intents]
    if not keys:
        return
    try:
        referenced = release_material_intents(connect_source, workspace_id, keys)
    except Exception:
        # #204 broad-except audit: commit outcome may be unknown. Retaining rows
        # and objects is the only safe choice; never mask the original failure.
        logger.exception("Cannot release package-share material intents; retaining %s", keys)
        return
    for key in keys:
        if key in referenced:
            continue
        try:
            storage.delete_object(key)
        except (ClientError, BotoCoreError, OSError):
            logger.exception("Package-share material cleanup failed: %s", key)
