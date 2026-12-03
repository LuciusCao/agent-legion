from __future__ import annotations

import io
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest

from server.app.services.package_shares import PackageSharesService
from server.app.services.release_package_build import ReleasePackageBuildSuperseded
from tests.fakes.storage import FakeObjectStorage
from tests.services.artifact_release.release_package_helpers import (
    create_job,
    make_service,
    put_artifact,
    set_manifest,
)


def _pending_package(job_db, settings, storage, workspace: str, payload: bytes):
    service = make_service(job_db, settings, storage)
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, payload)
    set_manifest(job_db, workspace, ["result.json"])
    accepted = service.intake.accept(
        workspace, job_ids=[job["id"]], idempotency_key="pending", created_by="user:test"
    )
    package_id = int(accepted["package"]["id"])
    item = job_db.list_release_package_items(package_id)[0]
    return service, job, package_id, item


def _release_stale_when_successor_waits_or_finalizes(
    monkeypatch,
    job_db,
    package_id: int,
    allow_stale_failure: threading.Event,
    successor_ready: threading.Event | None = None,
) -> None:
    from server.app.services import release_package_build as build_module

    original_lock = build_module.release_package_file_lock

    def observed_lock(packages_dir, workspace_id, requested_package_id):
        lock = original_lock(packages_dir, workspace_id, requested_package_id)
        if threading.current_thread().name != "B" or requested_package_id != package_id:
            return lock

        @contextmanager
        def observed():
            current_item = job_db.list_release_package_items(package_id)[0]
            if current_item["status"] == "pending":
                allow_stale_failure.set()
            with lock:
                yield

        return observed()

    monkeypatch.setattr(build_module, "release_package_file_lock", observed_lock)
    original_finalize = job_db.finalize_release_package

    def release_after_successor_ready(*args, **kwargs):
        finalized = original_finalize(*args, **kwargs)
        if threading.current_thread().name == "B" and finalized is not None:
            if successor_ready is not None:
                successor_ready.set()
            allow_stale_failure.set()
        return finalized

    monkeypatch.setattr(job_db, "finalize_release_package", release_after_successor_ready)


def test_stale_attempt_cleanup_preserves_successor_ready_snapshot(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service_a = make_service(job_db, settings, storage)
    service_b = make_service(job_db, settings, storage)
    workspace = "release-stale-snapshot-cleanup"
    target_workspace = "release-stale-snapshot-share"
    job_db.create_workspace(target_workspace)
    job = create_job(job_db, workspace, "job")
    payload = b"successor-ready-payload"
    put_artifact(job_db, storage, job, payload)
    set_manifest(job_db, workspace, ["result.json"])
    accepted = service_a.intake.accept(
        workspace, job_ids=[job["id"]], idempotency_key="stale-cleanup", created_by="user:test"
    )
    package_id = int(accepted["package"]["id"])
    item = job_db.list_release_package_items(package_id)[0]
    source_key = str(item["source_storage_key"])
    target_key = str(item["storage_key"])
    source_started = threading.Event()
    allow_stale_failure = threading.Event()
    claimed_tokens: dict[str, str] = {}

    original_claim = job_db.claim_release_package_build

    def record_claim(requested_id, token, **kwargs):
        claimed = original_claim(requested_id, token, **kwargs)
        if claimed is not None:
            claimed_tokens[threading.current_thread().name] = token
        return claimed

    monkeypatch.setattr(job_db, "claim_release_package_build", record_claim)

    original_open_stream = storage.open_stream

    class StalledSource(io.BytesIO):
        def read(self, size=-1):
            source_started.set()
            assert allow_stale_failure.wait(timeout=20)
            raise ConnectionError("injected stale source read failure")

    def controlled_open_stream(storage_key, **kwargs):
        if threading.current_thread().name == "A" and storage_key == source_key:
            return StalledSource()
        return original_open_stream(storage_key, **kwargs)

    monkeypatch.setattr(storage, "open_stream", controlled_open_stream)

    _release_stale_when_successor_waits_or_finalizes(
        monkeypatch, job_db, package_id, allow_stale_failure
    )

    def build(service, name):
        threading.current_thread().name = name
        return service.builder.build(workspace, package_id)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            stale = pool.submit(build, service_a, "A")
            assert source_started.wait(timeout=10)
            with job_db.write() as conn:
                conn.execute(
                    "update workspace_packages set build_claimed_at="
                    "current_timestamp - interval '1 day' where id=%s",
                    (package_id,),
                )
            successor = pool.submit(build, service_b, "B")
            successor_package = successor.result(timeout=30)
            with pytest.raises(ReleasePackageBuildSuperseded):
                stale.result(timeout=30)
    finally:
        allow_stale_failure.set()

    assert successor_package["status"] == "ready"
    assert claimed_tokens["A"] != claimed_tokens["B"]
    assert storage.objects[target_key] == payload

    zip_path = service_b.builder._zip_path(workspace, package_id)
    zip_path.unlink()
    _, rebuilt_path = service_b.resolve_workspace_package_download(workspace, package_id)
    with zipfile.ZipFile(rebuilt_path) as archive:
        assert archive.read(f"{job['id']}/result.json") == payload

    receipt = PackageSharesService(job_db, storage).share(
        workspace,
        package_id,
        target_workspace_id=target_workspace,
        idempotency_key="stale-cleanup-share",
        created_by="user:editor",
    )
    assert receipt["status"] == "ready"
    assert [call[0] for call in storage.copy_calls] == [target_key]


def test_stale_attempt_cannot_put_after_successor_is_ready(job_db, settings, monkeypatch) -> None:
    storage = FakeObjectStorage()
    payload = b"serialized-put-payload"
    service_a, _, package_id, item = _pending_package(
        job_db, settings, storage, "release-stale-put", payload
    )
    service_b = make_service(job_db, settings, storage)
    target_key = str(item["storage_key"])
    put_started = threading.Event()
    allow_stale_put = threading.Event()
    successor_ready = threading.Event()
    stale_put_after_ready: list[bool] = []
    original_put = storage.put_stream

    def controlled_put(storage_key, stream, size_bytes, **kwargs):
        if threading.current_thread().name == "A" and storage_key == target_key:
            put_started.set()
            assert allow_stale_put.wait(timeout=20)
            stale_put_after_ready.append(successor_ready.is_set())
        return original_put(storage_key, stream, size_bytes, **kwargs)

    monkeypatch.setattr(storage, "put_stream", controlled_put)
    _release_stale_when_successor_waits_or_finalizes(
        monkeypatch, job_db, package_id, allow_stale_put, successor_ready
    )

    def build(service, name):
        threading.current_thread().name = name
        return service.builder.build("release-stale-put", package_id)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            stale = pool.submit(build, service_a, "A")
            assert put_started.wait(timeout=10)
            with job_db.write() as conn:
                conn.execute(
                    "update workspace_packages set build_claimed_at="
                    "current_timestamp - interval '1 day' where id=%s",
                    (package_id,),
                )
            successor = pool.submit(build, service_b, "B")
            assert successor.result(timeout=30)["status"] == "ready"
            with pytest.raises(ReleasePackageBuildSuperseded):
                stale.result(timeout=30)
    finally:
        allow_stale_put.set()

    assert stale_put_after_ready == [False]
    assert storage.objects[target_key] == payload


@pytest.mark.parametrize("failure", ["head", "put", "read"])
def test_same_attempt_storage_failures_keep_cleanup_semantics(
    job_db, settings, monkeypatch, failure: str
) -> None:
    storage = FakeObjectStorage()
    payload = b"same-attempt-cleanup"
    service, _, package_id, item = _pending_package(
        job_db, settings, storage, f"release-same-attempt-{failure}", payload
    )
    source_key = str(item["source_storage_key"])
    target_key = str(item["storage_key"])
    if failure == "head":
        storage.objects[target_key] = payload
        original_head = storage.head_object

        def fail_head(storage_key):
            if storage_key == target_key:
                raise ConnectionError("injected HEAD failure")
            return original_head(storage_key)

        monkeypatch.setattr(storage, "head_object", fail_head)
        expected_reason = "snapshot_read_failed"
    elif failure == "put":
        original_put = storage.put_stream

        def put_then_fail(*args, **kwargs):
            original_put(*args, **kwargs)
            raise ConnectionError("injected PUT failure")

        monkeypatch.setattr(storage, "put_stream", put_then_fail)
        expected_reason = "snapshot_write_failed"
    else:
        original_open = storage.open_stream

        def fail_target_read(storage_key, **kwargs):
            if storage_key == target_key:
                raise ConnectionError("injected target GET failure")
            return original_open(storage_key, **kwargs)

        monkeypatch.setattr(storage, "open_stream", fail_target_read)
        expected_reason = "snapshot_missing"

    package = service.builder.build(f"release-same-attempt-{failure}", package_id)

    assert package["status"] == "failed"
    package_job = job_db.list_release_package_jobs(package_id)[0]
    assert package_job["reason_code"] == expected_reason
    assert target_key not in storage.objects
    assert target_key in storage.deleted
    assert storage.objects[source_key] == payload


def test_non_stale_claim_conflict_leaves_owner_lifecycle_unchanged(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    workspace = "release-non-stale-claim"
    payload = b"owner-payload"
    service_a, _, package_id, item = _pending_package(job_db, settings, storage, workspace, payload)
    service_b = make_service(job_db, settings, storage)
    source_key = str(item["source_storage_key"])
    target_key = str(item["storage_key"])
    source_started = threading.Event()
    allow_source = threading.Event()
    original_open = storage.open_stream

    class BlockedSource(io.BytesIO):
        def read(self, size=-1):
            source_started.set()
            assert allow_source.wait(timeout=20)
            return super().read(size)

    def controlled_open(storage_key, **kwargs):
        if threading.current_thread().name == "A" and storage_key == source_key:
            return BlockedSource(payload)
        return original_open(storage_key, **kwargs)

    monkeypatch.setattr(storage, "open_stream", controlled_open)

    def build_owner():
        threading.current_thread().name = "A"
        return service_a.builder.build(workspace, package_id)

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            owner = pool.submit(build_owner)
            assert source_started.wait(timeout=10)
            token = job_db.get_workspace_package(workspace, package_id)["build_token"]
            with pytest.raises(ReleasePackageBuildSuperseded):
                service_b.builder.build(workspace, package_id)
            assert job_db.get_workspace_package(workspace, package_id)["build_token"] == token
            allow_source.set()
            assert owner.result(timeout=30)["status"] == "ready"
    finally:
        allow_source.set()

    assert storage.objects[target_key] == payload
    assert storage.put_calls == 1
