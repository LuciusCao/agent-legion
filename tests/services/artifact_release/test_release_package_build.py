from __future__ import annotations

import hashlib
import zipfile

import pytest

from server.app.services.release_package_intake import ReleasePackageConflictError
from server.app.storage_paths import resolve_job_dir
from tests.fakes.storage import FakeObjectStorage
from tests.services.artifact_release.release_package_helpers import (
    create_job,
    make_service,
    put_artifact,
    set_manifest,
    write_local_artifact,
)


def test_raw_gzip_snapshots_idempotency_and_source_preservation(job_db, settings) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-raw"
    raw_job = create_job(job_db, workspace, "raw")
    gzip_job = create_job(job_db, workspace, "gzip")
    raw = b'{"raw":true}\n'
    compressed = b'{"gzip":true}\n'
    put_artifact(job_db, storage, raw_job, raw)
    put_artifact(job_db, storage, gzip_job, compressed, gzipped=True)
    manifest = set_manifest(job_db, workspace, ["result.json"])
    source = resolve_job_dir(raw_job, settings.jobs_dir) / "source.mp4"
    source.write_bytes(b"source-input")

    kwargs = {
        "expected_manifest_revision": manifest["revision"],
        "expected_manifest_hash": manifest["manifest_hash"],
        "idempotency_key": "release-request-1",
    }
    result = service.package(workspace, [raw_job["id"], gzip_job["id"]], **kwargs)

    assert result["package_status"] == "ready"
    assert result["succeeded_count"] == 2
    package_id = result["package_id"]
    items = job_db.list_release_package_items(package_id)
    assert [item["content_hash"] for item in items] == [
        hashlib.sha256(raw).hexdigest(),
        hashlib.sha256(compressed).hexdigest(),
    ]
    assert [item["size_bytes"] for item in items] == [len(raw), len(compressed)]
    assert {storage.objects[item["storage_key"]] for item in items} == {raw, compressed}
    assert all(item["artifact_version"] for item in items)
    assert source.read_bytes() == b"source-input"

    package_path = service.resolve_workspace_package_download(workspace, package_id)[1]
    entry_paths = {item["job_id"]: item["entry_path"] for item in items}
    with zipfile.ZipFile(package_path) as archive:
        assert archive.read(entry_paths[raw_job["id"]]) == raw
        assert archive.read(entry_paths[gzip_job["id"]]) == compressed
        manifest_json = archive.read("manifest.json")
    assert str(package_id).encode() in manifest_json

    object_count = len(storage.objects)
    replay = service.package(workspace, [raw_job["id"], gzip_job["id"]], **kwargs)
    assert replay["package_id"] == package_id
    assert len(storage.objects) == object_count
    with pytest.raises(ReleasePackageConflictError):
        service.package(workspace, [raw_job["id"]], **kwargs)


def test_partial_and_zero_success_terminal_rules(job_db, settings) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-partial"
    good = create_job(job_db, workspace, "good")
    missing = create_job(job_db, workspace, "missing")
    put_artifact(job_db, storage, good, b"good")
    set_manifest(job_db, workspace, ["result.json"])

    partial = service.package(workspace, [good["id"], missing["id"]])
    assert partial["package_status"] == "ready_with_failures"
    assert (partial["succeeded_count"], partial["failed_count"]) == (1, 1)
    assert partial["results"][1]["reason_code"] == "artifact_missing"
    assert partial["download_url"].endswith(f"/packages/{partial['package_id']}/download")

    other = "release-all-failed"
    failed_job = create_job(job_db, other, "missing")
    set_manifest(job_db, other, ["result.json"])
    failed = service.package(other, [failed_job["id"]])
    assert failed["package_status"] == "failed"
    assert failed["package_manifest_hash"] is None
    assert failed["download_url"] is None
    package = job_db.get_workspace_package(other, failed["package_id"])
    assert package["path"] == "" and package["size_bytes"] == 0


def test_local_legacy_snapshot_and_ambiguous_names_fail_closed(job_db, settings) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-local"
    local = create_job(job_db, workspace, "local")
    payload = b"local-legacy"
    write_local_artifact(local, settings, payload)
    set_manifest(job_db, workspace, ["result.json"])
    result = service.package(workspace, [local["id"]])
    assert result["package_status"] == "ready"
    item = job_db.list_release_package_items(result["package_id"])[0]
    assert item["source_storage_key"] == ""
    assert item["content_hash"] == hashlib.sha256(payload).hexdigest()
    assert storage.objects[item["storage_key"]] == payload

    ambiguous = create_job(job_db, workspace, "ambiguous")
    put_artifact(job_db, storage, ambiguous, b"one", node_key="produce")
    put_artifact(job_db, storage, ambiguous, b"two", node_key="other")
    result = service.package(workspace, [ambiguous["id"]], idempotency_key="ambiguous")
    assert result["package_status"] == "failed"
    assert result["results"][0]["reason_code"] == "ambiguous_artifact"


@pytest.mark.parametrize("failure", ["hash", "missing"])
def test_source_identity_failures_are_per_job(job_db, settings, failure: str) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = f"release-source-{failure}"
    job = create_job(job_db, workspace, "bad")
    row = put_artifact(
        job_db,
        storage,
        job,
        b"actual",
        content_hash="0" * 64 if failure == "hash" else None,
    )
    if failure == "missing":
        del storage.objects[row["storage_key"]]
    set_manifest(job_db, workspace, ["result.json"])

    result = service.package(workspace, [job["id"]])

    assert result["package_status"] == "failed"
    expected = "source_hash_mismatch" if failure == "hash" else "source_version_unavailable"
    assert result["results"][0]["reason_code"] == expected
    items = job_db.list_release_package_items(result["package_id"])
    assert [item["status"] for item in items] == ["failed"]


def test_crash_after_item_commit_replays_without_recopy(job_db, settings, monkeypatch) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-replay"
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"replay")
    set_manifest(job_db, workspace, ["result.json"])
    original = job_db.mark_release_package_item_ready

    def crash_after_commit(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("simulated post-commit crash")

    monkeypatch.setattr(job_db, "mark_release_package_item_ready", crash_after_commit)
    with pytest.raises(RuntimeError, match="post-commit"):
        service.package(workspace, [job["id"]], idempotency_key="replay")

    monkeypatch.setattr(job_db, "mark_release_package_item_ready", original)
    puts = storage.put_calls
    result = service.package(workspace, [job["id"]], idempotency_key="replay")
    assert result["package_status"] == "ready"
    assert storage.put_calls == puts
    assert len(job_db.list_release_package_items(result["package_id"])) == 1


def test_rerun_does_not_change_existing_package_or_rebuilt_zip(job_db, settings) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-rerun"
    job = create_job(job_db, workspace, "job")
    old = put_artifact(job_db, storage, job, b"old", attempt="a" * 32)
    set_manifest(job_db, workspace, ["result.json"])
    result = service.package(workspace, [job["id"]])
    package_id = result["package_id"]
    old_items = job_db.list_release_package_items(package_id)
    old_snapshot = storage.objects[old_items[0]["storage_key"]]

    put_artifact(job_db, storage, job, b"new", attempt="b" * 32)
    del storage.objects[old["storage_key"]]
    package_path = service.resolve_workspace_package_download(workspace, package_id)[1]
    package_path.unlink()
    rebuilt_path = service.resolve_workspace_package_download(workspace, package_id)[1]
    with zipfile.ZipFile(rebuilt_path) as archive:
        assert archive.read(old_items[0]["entry_path"]) == b"old"
    assert job_db.list_release_package_items(package_id) == old_items
    assert old_snapshot == b"old"


def test_legacy_artifact_name_alias_matches_canonical_manifest(job_db, settings) -> None:
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    workspace = "release-alias"
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"alias", name="./result.json")
    set_manifest(job_db, workspace, ["result.json"])

    result = service.package(workspace, [job["id"]])

    assert result["package_status"] == "ready"
    item = job_db.list_release_package_items(result["package_id"])[0]
    assert item["artifact_name"] == "result.json"
    assert storage.objects[item["storage_key"]] == b"alias"
