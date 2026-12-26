"""Material/release-package ownership and age gates used by streaming S3 GC."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from server.app.services import s3_material_gc
from server.app.services.s3_jobs_gc import ObjectEntry

pytestmark = pytest.mark.no_db

NOW = datetime.now(UTC)
_MID = "m_" + "e" * 32
_NEW = f"ws1/{'a' * 64}/v2g0/{_MID}/doc.txt"
_LEGACY = f"ws1/{'a' * 64}/g0/doc.txt"


def _entry(key: str, *, hours_old: float = 48.0) -> ObjectEntry:
    return ObjectEntry(key, NOW - timedelta(hours=hours_old), 10)


@pytest.mark.parametrize(
    ("key", "hours_old", "grace_hours", "reason"),
    [
        (_NEW, 48.0, 24.0, "candidate"),
        (_NEW, 2.0, 0.0, "candidate"),
        (_NEW, 0.5, 0.0, "material_age_floor"),
        (_NEW, 2.0, 24.0, "within_grace"),
        (_LEGACY, 48.0, 0.0, "legacy_key"),
        (f"ws1/{'a' * 64}/g0/{_MID}/doc.txt", 48.0, 0.0, "legacy_key"),
        (f"ws1/{'a' * 64}/inline-{'d' * 32}", 48.0, 0.0, "legacy_key"),
        (f"jobs/{'a' * 64}/v2g3/{_MID}/x.bin", 48.0, 0.0, "candidate"),
        ("release-packages/ws/1/item/raw", 48.0, 0.0, "candidate"),
        ("release-packages/ws/1/item/not-raw", 48.0, 0.0, "legacy_key"),
    ],
)
def test_material_scan_reason_table(key, hours_old, grace_hours, reason) -> None:
    assert (
        s3_material_gc.material_scan_reason(
            _entry(key, hours_old=hours_old), grace_hours=grace_hours, now=NOW
        )
        == reason
    )


def test_release_package_owned_key_grammar() -> None:
    assert s3_material_gc.release_package_key_owned("release-packages/ws/1/item/raw")
    assert not s3_material_gc.release_package_key_owned("release-packages/ws/1/item/raw/extra")
    assert not s3_material_gc.release_package_key_owned("release-packages/ws/1/item/other")
    assert not s3_material_gc.release_package_key_owned("jobs/ws/1/item/raw")


def test_shared_resource_and_jobs_prefixes_are_not_material_root_candidates() -> None:
    from server.app.services.shared_resources.keys import KEY_PREFIX

    assert s3_material_gc.SHARED_RESOURCES_PREFIX == KEY_PREFIX
    assert "shared-resources/r/v/g0/file".startswith(s3_material_gc.MATERIAL_ROOT_EXCLUDED_PREFIXES)
    assert ("jobs/ws/job/.v/" + "a" * 32 + "/out.json").startswith(
        s3_material_gc.MATERIAL_ROOT_EXCLUDED_PREFIXES
    )
    assert not _NEW.startswith(s3_material_gc.MATERIAL_ROOT_EXCLUDED_PREFIXES)
