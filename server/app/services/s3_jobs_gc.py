"""Bounded S3 GC primitives; orchestration lives in ``s3_gc_runner``."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

from server.app.jobs.queries import JobQueries
from server.app.services.s3_gc_report import ObjectEntry, error_evidence, key_fingerprint
from server.app.services.s3_job_authority_gc import (
    JOBS_PREFIX,
    STAGING_PREFIX,
    _rollback_backup_exempt,
    job_authority_key_single_use,
    material_key_single_use,
    material_shaped_key,
)

if TYPE_CHECKING:
    from server.app.services.s3_gc_report import AtomicJsonlReport, GcSummary

logger = logging.getLogger(__name__)

DEFAULT_GRACE_HOURS = 24.0
DEFAULT_STAGING_GRACE_HOURS = 24.0
KEY_PAGE_SIZE = 1000
DELETE_BATCH = 1000

Lister = Callable[[str], Iterator[ObjectEntry]]
KeyExistence = Callable[[list[str]], set[str]]


class BatchDeleter(Protocol):
    def delete_objects(self, Bucket: str, Delete: dict[str, Any]) -> dict[str, Any]: ...


def _past_grace(entry: ObjectEntry, cutoff: datetime) -> bool:
    modified = entry.last_modified
    if modified.tzinfo is None:
        modified = modified.replace(tzinfo=UTC)
    return modified < cutoff


def job_staging_key_single_use(key: str) -> bool:
    """Staging keys carry a single-use request/lease id and a non-empty relative name."""
    parts = key.split("/")
    return (
        len(parts) >= 5
        and parts[0] == STAGING_PREFIX.rstrip("/")
        and all(parts[:4])
        and all(parts[4:])
    )


def make_db_key_existence(queries: JobQueries) -> KeyExistence:
    """Probe only candidate pages; full-root snapshots are forbidden on this path."""
    return lambda keys: set(queries.scan_object_storage_keys(keys))


def _batches(entries: list[ObjectEntry], size: int = DELETE_BATCH) -> Iterator[list[ObjectEntry]]:
    for offset in range(0, len(entries), size):
        yield entries[offset : offset + size]


def delete_batch(
    client: BatchDeleter,
    bucket: str,
    batch: list[ObjectEntry],
    lane: str,
    summary: GcSummary,
    reporter: AtomicJsonlReport | None,
) -> None:
    """Record each S3 outcome; failed keys stay orphaned for a later independent run."""
    try:
        response = client.delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": entry.key} for entry in batch], "Quiet": True},
        )
    except Exception as exc:
        # #204 broad-except audit: S3 transport failures affect only this batch; every key is
        # reported as an error and remains a later-scan candidate. No exception text or key is
        # logged, while the local JSONL retains a sanitized type for each affected key.
        _record_delete_errors(batch, lane, error_evidence(type(exc).__name__), summary, reporter)
        _log_delete_errors(lane, batch, type(exc).__name__)
        return

    raw_errors = response.get("Errors", []) if isinstance(response, dict) else []
    malformed = not isinstance(response, dict) or not isinstance(raw_errors, list)
    if not isinstance(raw_errors, list):
        raw_errors = []
    batch_keys = {entry.key for entry in batch}
    errors: dict[str, dict[str, str]] = {}
    for raw in raw_errors:
        key = raw.get("Key") if isinstance(raw, dict) else None
        if key not in batch_keys or key in errors:
            malformed = True
            continue
        errors[str(key)] = error_evidence(raw.get("Code"), raw.get("Message"))
    if malformed:
        for entry in batch:
            errors.setdefault(entry.key, error_evidence("InvalidDeleteResponse"))
    for entry in batch:
        error = errors.get(entry.key)
        reason = "delete_error" if error is not None else "deleted"
        summary.record("apply", lane, reason, entry)
        if reporter is not None:
            reporter.emit("apply", lane, reason, entry, error=error)
    if errors:
        failed = [entry for entry in batch if entry.key in errors]
        code = next(iter(errors.values()))["code"]
        _log_delete_errors(lane, failed, code)


def _record_delete_errors(
    batch: list[ObjectEntry],
    lane: str,
    error: dict[str, str],
    summary: GcSummary,
    reporter: AtomicJsonlReport | None,
) -> None:
    for entry in batch:
        summary.record("apply", lane, "delete_error", entry)
        if reporter is not None:
            reporter.emit("apply", lane, "delete_error", entry, error=error)


def _log_delete_errors(lane: str, entries: list[ObjectEntry], code: str) -> None:
    samples = ",".join(key_fingerprint(entry.key) for entry in entries[:4])
    logger.warning(
        "s3 GC object removal errors lane=%s affected=%d error_sha256_16=%s key_sha256_16=%s",
        lane,
        len(entries),
        key_fingerprint(code),
        samples,
    )


__all__ = [
    "DELETE_BATCH",
    "DEFAULT_GRACE_HOURS",
    "DEFAULT_STAGING_GRACE_HOURS",
    "JOBS_PREFIX",
    "KEY_PAGE_SIZE",
    "STAGING_PREFIX",
    "ObjectEntry",
    "_rollback_backup_exempt",
    "job_authority_key_single_use",
    "material_key_single_use",
    "material_shaped_key",
]
