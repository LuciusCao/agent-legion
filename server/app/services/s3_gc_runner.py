"""Independent bounded dry-run/apply scans for unreachable S3 objects (#1696 P3)."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack
from datetime import UTC, datetime, timedelta
from typing import Any

from server.app.services.s3_gc_report import (
    AtomicJsonlReport,
    GcSummary,
    ObjectEntry,
    error_evidence,
    key_fingerprint,
)
from server.app.services.s3_job_authority_gc import (
    _rollback_backup_exempt,
    job_authority_key_single_use,
    material_shaped_key,
)
from server.app.services.s3_jobs_gc import (
    DEFAULT_GRACE_HOURS,
    DEFAULT_STAGING_GRACE_HOURS,
    DELETE_BATCH,
    JOBS_PREFIX,
    KEY_PAGE_SIZE,
    STAGING_PREFIX,
    BatchDeleter,
    KeyExistence,
    Lister,
    _batches,
    _past_grace,
    delete_batch,
    job_staging_key_single_use,
)
from server.app.services.s3_material_gc import (
    RELEASE_PACKAGES_PREFIX,
    SHARED_RESOURCES_PREFIX,
    material_scan_reason,
)

logger = logging.getLogger(__name__)

ConnRevalidate = Callable[[Any, list[str]], set[str]]
AuthorityGuard = Callable[[list[str]], AbstractContextManager[tuple[Any, set[str]]]]


def run_gc(
    lister: Lister,
    key_exists: KeyExistence,
    *,
    grace_hours: float = DEFAULT_GRACE_HOURS,
    staging_grace_hours: float = DEFAULT_STAGING_GRACE_HOURS,
    apply: bool = False,
    client: BatchDeleter | None = None,
    bucket: str | None = None,
    revalidate: KeyExistence | None = None,
    revalidate_tx: ConnRevalidate | None = None,
    authority_guard: AuthorityGuard | None = None,
    now: datetime | None = None,
    clock: Callable[[], datetime] | None = None,
    page_size: int = KEY_PAGE_SIZE,
    delete_batch_size: int = DELETE_BATCH,
    sample_limit: int = 8,
    reporter: AtomicJsonlReport | None = None,
) -> GcSummary:
    """Scan one fresh object stream; an apply run never consumes a previous report."""
    _validate_options(grace_hours, staging_grace_hours, page_size, delete_batch_size, sample_limit)
    if apply and (client is None or not bucket or revalidate is None):
        raise ValueError("apply requires client, bucket and fresh revalidate")
    scan_now = now or datetime.now(UTC)
    delete_clock = clock or (lambda: datetime.now(UTC))
    summary = GcSummary("apply" if apply else "dry-run", sample_limit=sample_limit)
    for prefix, root_lane in ((STAGING_PREFIX, False), (JOBS_PREFIX, False), ("", True)):
        for page in _pages(lister, prefix, page_size, root_lane=root_lane):
            candidates = _scan_page(
                page,
                key_exists,
                grace_hours=grace_hours,
                staging_grace_hours=staging_grace_hours,
                now=scan_now,
                summary=summary,
                reporter=reporter,
            )
            if apply:
                assert client is not None and bucket is not None and revalidate is not None
                _apply_candidates(
                    candidates,
                    client=client,
                    bucket=bucket,
                    revalidate=revalidate,
                    revalidate_tx=revalidate_tx,
                    authority_guard=authority_guard,
                    grace_hours=grace_hours,
                    staging_grace_hours=staging_grace_hours,
                    clock=delete_clock,
                    batch_size=delete_batch_size,
                    summary=summary,
                    reporter=reporter,
                )
    return summary


def _validate_options(
    grace_hours: float,
    staging_grace_hours: float,
    page_size: int,
    delete_batch_size: int,
    sample_limit: int,
) -> None:
    for name, value in (("grace_hours", grace_hours), ("staging_grace_hours", staging_grace_hours)):
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"{name} must be finite and non-negative")
    for name, value, maximum in (
        ("page_size", page_size, KEY_PAGE_SIZE),
        ("delete_batch_size", delete_batch_size, DELETE_BATCH),
        ("sample_limit", sample_limit, 100),
    ):
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= maximum:
            raise ValueError(f"{name} must be between 0 and {maximum}")
        if name != "sample_limit" and value == 0:
            raise ValueError(f"{name} must be positive")


def _pages(
    lister: Lister, prefix: str, size: int, *, root_lane: bool
) -> Iterator[list[ObjectEntry]]:
    page: list[ObjectEntry] = []
    for entry in lister(prefix):
        if root_lane and entry.key.startswith((JOBS_PREFIX, STAGING_PREFIX)):
            continue
        page.append(entry)
        if len(page) >= size:
            yield page
            page = []
    if page:
        yield page


def _scan_page(
    page: list[ObjectEntry],
    key_exists: KeyExistence,
    *,
    grace_hours: float,
    staging_grace_hours: float,
    now: datetime,
    summary: GcSummary,
    reporter: AtomicJsonlReport | None,
) -> list[tuple[str, ObjectEntry]]:
    probe = [entry for entry in page if not entry.key.startswith(SHARED_RESOURCES_PREFIX)]
    known = key_exists([entry.key for entry in probe]) if probe else set()
    candidates: list[tuple[str, ObjectEntry]] = []
    for entry in page:
        lane = _lane(entry.key)
        reason = _scan_reason(
            entry,
            lane,
            known,
            grace_hours=grace_hours,
            staging_grace_hours=staging_grace_hours,
            now=now,
        )
        summary.record("scan", lane, reason, entry)
        if reporter is not None:
            reporter.emit("scan", lane, reason, entry)
        if reason == "candidate":
            candidates.append((lane, entry))
    return candidates


def _lane(key: str) -> str:
    if key.startswith(SHARED_RESOURCES_PREFIX):
        return "shared_resource"
    if material_shaped_key(key):
        return "material"
    if key.startswith(RELEASE_PACKAGES_PREFIX):
        return "release_package"
    if key.startswith(JOBS_PREFIX):
        return "authority"
    if key.startswith(STAGING_PREFIX):
        return "staging"
    return "material"


def _scan_reason(
    entry: ObjectEntry,
    lane: str,
    known: set[str],
    *,
    grace_hours: float,
    staging_grace_hours: float,
    now: datetime,
) -> str:
    if lane == "shared_resource":
        return "protected_prefix"
    if _rollback_backup_exempt(entry.key):
        return "rollback_protected"
    if entry.key in known:
        return "referenced"
    if lane in ("material", "release_package"):
        return material_scan_reason(entry, grace_hours, now)
    grace = grace_hours if lane == "authority" else staging_grace_hours
    if not _past_grace(entry, now - timedelta(hours=grace)):
        return "within_grace"
    if lane == "authority":
        return "candidate" if job_authority_key_single_use(entry.key) else "legacy_key"
    return "candidate" if job_staging_key_single_use(entry.key) else "unsupported_key"


def _apply_candidates(
    candidates: list[tuple[str, ObjectEntry]],
    *,
    client: BatchDeleter,
    bucket: str,
    revalidate: KeyExistence,
    revalidate_tx: ConnRevalidate | None,
    authority_guard: AuthorityGuard | None,
    grace_hours: float,
    staging_grace_hours: float,
    clock: Callable[[], datetime],
    batch_size: int,
    summary: GcSummary,
    reporter: AtomicJsonlReport | None,
) -> None:
    for lane in ("authority", "staging", "material", "release_package"):
        entries = [entry for candidate_lane, entry in candidates if candidate_lane == lane]
        for batch in _batches(entries, batch_size):
            _apply_batch(
                lane,
                batch,
                client=client,
                bucket=bucket,
                revalidate=revalidate,
                revalidate_tx=revalidate_tx,
                authority_guard=authority_guard,
                grace_hours=grace_hours,
                staging_grace_hours=staging_grace_hours,
                clock=clock,
                summary=summary,
                reporter=reporter,
            )


def _apply_batch(
    lane: str,
    batch: list[ObjectEntry],
    *,
    client: BatchDeleter,
    bucket: str,
    revalidate: KeyExistence,
    revalidate_tx: ConnRevalidate | None,
    authority_guard: AuthorityGuard | None,
    grace_hours: float,
    staging_grace_hours: float,
    clock: Callable[[], datetime],
    summary: GcSummary,
    reporter: AtomicJsonlReport | None,
) -> None:
    delete_now = clock()
    eligible: list[ObjectEntry] = []
    for entry in batch:
        reason = _delete_recheck_reason(
            entry,
            lane,
            grace_hours=grace_hours,
            staging_grace_hours=staging_grace_hours,
            now=delete_now,
        )
        if reason is None:
            eligible.append(entry)
            continue
        summary.record("apply", lane, reason, entry)
        if reporter is not None:
            reporter.emit("apply", lane, reason, entry)
    if not eligible:
        return
    if lane == "authority":
        if authority_guard is None:
            _record_guard_error(eligible, "AuthorityGuardRequired", summary, reporter)
            return
        if revalidate_tx is None:
            _record_guard_error(eligible, "AuthorityConnectionRequired", summary, reporter)
            return
        with ExitStack() as stack:
            try:
                guard_conn, locked = stack.enter_context(
                    authority_guard([entry.key for entry in eligible])
                )
            except Exception as exc:
                # #204 broad-except audit: failure before guard acquisition authorizes no deletion;
                # all candidates remain for a later scan and only exception type/count/hash is logged.
                _record_guard_error(eligible, type(exc).__name__, summary, reporter)
                return
            locked_entries: list[ObjectEntry] = []
            for entry in eligible:
                if entry.key in locked:
                    locked_entries.append(entry)
                else:
                    summary.record("apply", lane, "guard_deferred", entry)
                    if reporter is not None:
                        reporter.emit("apply", lane, "guard_deferred", entry)
            if locked_entries:
                _revalidate_and_delete(
                    lane,
                    locked_entries,
                    client=client,
                    bucket=bucket,
                    revalidate=lambda keys: revalidate_tx(guard_conn, keys),
                    summary=summary,
                    reporter=reporter,
                )
        return
    _revalidate_and_delete(
        lane,
        eligible,
        client=client,
        bucket=bucket,
        revalidate=revalidate,
        summary=summary,
        reporter=reporter,
    )


def _revalidate_and_delete(
    lane: str,
    entries: list[ObjectEntry],
    *,
    client: BatchDeleter,
    bucket: str,
    revalidate: KeyExistence,
    summary: GcSummary,
    reporter: AtomicJsonlReport | None,
) -> None:
    try:
        known = revalidate([entry.key for entry in entries])
    except Exception as exc:
        # #204 broad-except audit: a failed fresh probe authorizes no deletion. Every key in this
        # batch remains an orphan candidate; logs retain only type/count/hash, never DB details.
        error = error_evidence(type(exc).__name__)
        for entry in entries:
            summary.record("apply", lane, "revalidate_error", entry)
            if reporter is not None:
                reporter.emit("apply", lane, "revalidate_error", entry, error=error)
        samples = ",".join(key_fingerprint(entry.key) for entry in entries[:4])
        logger.warning(
            "s3 GC fresh revalidate failed lane=%s affected=%d code=%s key_sha256_16=%s",
            lane,
            len(entries),
            type(exc).__name__,
            samples,
        )
        return
    still_orphans: list[ObjectEntry] = []
    for entry in entries:
        if entry.key in known:
            summary.record("apply", lane, "referenced", entry)
            if reporter is not None:
                reporter.emit("apply", lane, "referenced", entry)
        else:
            still_orphans.append(entry)
    if still_orphans:
        delete_batch(client, bucket, still_orphans, lane, summary, reporter)


def _record_guard_error(
    entries: list[ObjectEntry],
    code: str,
    summary: GcSummary,
    reporter: AtomicJsonlReport | None,
) -> None:
    error = error_evidence(code)
    for entry in entries:
        summary.record("apply", "authority", "guard_error", entry)
        if reporter is not None:
            reporter.emit("apply", "authority", "guard_error", entry, error=error)
    samples = ",".join(key_fingerprint(entry.key) for entry in entries[:4])
    logger.warning(
        "s3 GC authority guard failed affected=%d code=%s key_sha256_16=%s",
        len(entries),
        code,
        samples,
    )


def _delete_recheck_reason(
    entry: ObjectEntry,
    lane: str,
    *,
    grace_hours: float,
    staging_grace_hours: float,
    now: datetime,
) -> str | None:
    if _rollback_backup_exempt(entry.key):
        return "unsupported_key"
    if lane in ("material", "release_package"):
        reason = material_scan_reason(entry, grace_hours, now)
        if reason == "candidate":
            return None
        return "unsupported_key" if reason == "legacy_key" else "cutoff_recheck"
    if lane == "authority" and not job_authority_key_single_use(entry.key):
        return "unsupported_key"
    if lane == "staging" and not job_staging_key_single_use(entry.key):
        return "unsupported_key"
    grace = grace_hours if lane == "authority" else staging_grace_hours
    if not _past_grace(entry, now - timedelta(hours=grace)):
        return "cutoff_recheck"
    return None


__all__ = ["run_gc"]
