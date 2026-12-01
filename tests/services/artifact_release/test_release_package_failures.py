from __future__ import annotations

from datetime import UTC, datetime

from server.app.services.release_package_objects import ReleasePackageZipJobError
from server.app.services.s3_jobs_gc import ObjectEntry
from server.app.services.s3_material_gc import (
    partition_material_orphans,
    release_package_key_owned,
)
from tests.fakes.storage import FakeObjectStorage
from tests.services.artifact_release.release_package_helpers import (
    create_job,
    make_service,
    put_artifact,
    set_manifest,
)


def test_hashless_gzip_is_pinned_as_raw_at_intake(job_db, settings) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-hashless"
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"raw-hashless", gzipped=True, content_hash="")
    set_manifest(job_db, workspace, ["result.json"])

    result = service.package(workspace, [job["id"]])

    assert result["package_status"] == "ready"
    item = job_db.list_release_package_items(result["package_id"])[0]
    assert item["source_content_hash"]
    assert item["source_size_bytes"] == len(b"raw-hashless")
    assert item["size_bytes"] == len(b"raw-hashless")
    assert storage.objects[item["storage_key"]] == b"raw-hashless"


def test_snapshot_upload_failure_is_not_skipped(job_db, settings, monkeypatch) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-upload-failure"
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"payload")
    set_manifest(job_db, workspace, ["result.json"])

    def fail_upload(*_args, **_kwargs):
        raise ConnectionError("injected upload failure")

    monkeypatch.setattr(storage, "put_stream", fail_upload)
    result = service.package(workspace, [job["id"]])

    assert result["package_status"] == "failed"
    assert result["results"][0]["reason_code"] == "snapshot_write_failed"
    assert "injected upload failure" in result["results"][0]["message"]


def test_zip_failure_removes_whole_job_and_keeps_other_successes(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-zip-failure"
    bad = create_job(job_db, workspace, "bad")
    good = create_job(job_db, workspace, "good")
    put_artifact(job_db, storage, bad, b"bad")
    put_artifact(job_db, storage, good, b"good")
    set_manifest(job_db, workspace, ["result.json"])
    original = service.objects.write_zip
    injected = False

    def fail_first_zip(*args, **kwargs):
        nonlocal injected
        if not injected:
            injected = True
            raise ReleasePackageZipJobError(str(bad["id"]), "snapshot_read_failed", "injected")
        return original(*args, **kwargs)

    monkeypatch.setattr(service.objects, "write_zip", fail_first_zip)
    result = service.package(workspace, [bad["id"], good["id"]])

    assert result["package_status"] == "ready_with_failures"
    assert (result["succeeded_count"], result["failed_count"]) == (1, 1)
    assert result["results"][0]["reason_code"] == "snapshot_read_failed"
    package_jobs = job_db.list_release_package_jobs(result["package_id"])
    assert [job["status"] for job in package_jobs] == ["failed", "succeeded"]
    ready = job_db.list_release_package_items(result["package_id"], ready_only=True)
    assert [item["job_id"] for item in ready] == [good["id"]]


def test_release_snapshot_orphan_uses_single_use_age_gate() -> None:
    key = "release-packages/ws/123/item/raw"
    assert release_package_key_owned(key)
    old = ObjectEntry(key=key, last_modified=datetime(2020, 1, 1, tzinfo=UTC), size_bytes=1)
    split = partition_material_orphans([old], grace_hours=1, now=datetime(2026, 1, 1, tzinfo=UTC))
    assert split.deletable == [old]
    assert not split.report_only
