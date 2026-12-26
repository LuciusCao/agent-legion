"""Controlled release of authority-backed redundant CAS refs (#1695).

Dispatch still freezes every input through CAS. This slow maintenance pass only
drops a ref after the job has completed inside the recent incremental window,
passed its grace period, and proven the same uncompressed digest in a HEAD-live
authority object. It never changes ``job_artifacts``, deletes an authority
object, or unlinks a CAS blob; the existing zero-ref GC retains that duty.
A durable keyset cursor advances after every scanned row, including failures,
and resets only after an empty page completes a full cycle. One invocation
keeps consuming bounded pages under one high-watermark until that empty page;
the next hourly invocation handles new writes instead of capping a day at one page.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from server.app.jobs import JobQueries
from server.app.jobs.queries.artifact_ref_release_scan import cas_ref_release_cursor
from server.app.services.artifact_store import GC_GRACE_SECONDS
from server.app.services.job_artifact_objects import JobArtifactObjectStore

logger = logging.getLogger(__name__)

CAS_REF_RELEASE_WINDOW_DAYS = 1
CAS_REF_RELEASE_BATCH = 200
_CURSOR_KEY = "maintenance.cas_ref_release.cursor"


def release_redundant_cas_refs(
    store: JobArtifactObjectStore,
    job_db: JobQueries,
    *,
    window_days: int = CAS_REF_RELEASE_WINDOW_DAYS,
    grace_seconds: float = GC_GRACE_SECONDS,
    limit: int = CAS_REF_RELEASE_BATCH,
    scan_started_at: datetime | None = None,
) -> int:
    """Release eligible refs one at a time; return the number actually removed."""
    if not store.enabled:
        return 0
    scan_started_at = scan_started_at or datetime.now(UTC)
    options: dict = {
        "window_days": window_days,
        "grace_seconds": grace_seconds,
        "scan_started_at": scan_started_at,
    }
    released = 0
    while True:
        cursor = job_db.get_global_settings_document(_CURSOR_KEY) or {}
        candidates = job_db.scan_redundant_cas_ref_candidates(limit=limit, cursor=cursor, **options)
        if not candidates:
            job_db.put_global_settings_document(_CURSOR_KEY, {})
            break
        for candidate in candidates:
            if not candidate["eligible"]:
                continue
            try:
                if not store.authority_head_matches(candidate):
                    continue
                released += job_db.delete_redundant_cas_ref_after_head(candidate, **options)
            except Exception:
                # #204 broad-except audit: each ref is an independent best-effort
                # maintenance unit spanning HEAD and a conditional DB delete. Storage
                # failures, DB failures and unexpected per-row errors all leave the
                # ref in place unless the guarded delete already committed; a repeat
                # pass is idempotent either way. Keep the pass alive for other refs
                # and preserve the traceback for diagnosis.
                logger.warning(
                    "redundant CAS ref release failed for job %s node %s artifact %s",
                    candidate.get("job_id"),
                    candidate.get("node_key"),
                    candidate.get("name"),
                    exc_info=True,
                )
        job_db.put_global_settings_document(_CURSOR_KEY, cas_ref_release_cursor(candidates[-1]))
    return released
