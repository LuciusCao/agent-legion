"""Material and release-package key ownership gates for streaming S3 GC."""

from __future__ import annotations

from datetime import datetime, timedelta

from server.app.services.s3_gc_report import ObjectEntry
from server.app.services.s3_job_authority_gc import material_key_single_use
from server.app.services.s3_jobs_gc import JOBS_PREFIX, STAGING_PREFIX, _past_grace

MATERIAL_MIN_GRACE_HOURS = 1.0
SHARED_RESOURCES_PREFIX = "shared-resources/"
RELEASE_PACKAGES_PREFIX = "release-packages/"
MATERIAL_ROOT_EXCLUDED_PREFIXES = (JOBS_PREFIX, STAGING_PREFIX, SHARED_RESOURCES_PREFIX)


def release_package_key_owned(storage_key: str) -> bool:
    if not storage_key.startswith(RELEASE_PACKAGES_PREFIX):
        return False
    parts = storage_key.split("/")
    return len(parts) == 5 and all(parts) and parts[-1] == "raw"


def material_cutoff(grace_hours: float, now: datetime) -> datetime:
    return now - timedelta(hours=max(grace_hours, MATERIAL_MIN_GRACE_HOURS))


def material_scan_reason(entry: ObjectEntry, grace_hours: float, now: datetime) -> str:
    owned = material_key_single_use(entry.key) or release_package_key_owned(entry.key)
    if not owned:
        return "legacy_key"
    if not _past_grace(entry, now - timedelta(hours=grace_hours)):
        return "within_grace"
    if not _past_grace(entry, material_cutoff(grace_hours, now)):
        return "material_age_floor"
    return "candidate"
