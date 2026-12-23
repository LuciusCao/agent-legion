from __future__ import annotations

import hashlib
import uuid
from typing import Any

from server.app.services.package_shares import PackageSharesService
from tests.fakes.storage import FakeObjectStorage
from tests.services.artifact_release.release_package_helpers import (
    create_job,
    make_service,
    put_artifact,
    set_manifest,
)

SOURCE_WS = "package-share-source"
TARGET_WS = "package-share-target"


def ready_package(
    job_db: Any,
    settings: Any,
    storage: FakeObjectStorage,
    payloads: list[bytes],
    *,
    source_workspace_id: str = SOURCE_WS,
    target_workspace_id: str = TARGET_WS,
) -> tuple[dict[str, Any], list[dict[str, Any]], Any]:
    if job_db.get_workspace(target_workspace_id) is None:
        job_db.create_workspace(target_workspace_id)
    package_service = make_service(job_db, settings, storage)
    jobs = []
    for index, payload in enumerate(payloads):
        job = create_job(job_db, source_workspace_id, f"share-job-{index}")
        put_artifact(
            job_db,
            storage,
            job,
            payload,
            attempt=uuid.uuid5(
                uuid.NAMESPACE_URL, f"{source_workspace_id}:{index}:{payload!r}"
            ).hex,
        )
        jobs.append(job)
    set_manifest(job_db, source_workspace_id, ["result.json"])
    package = package_service.package(
        source_workspace_id,
        [str(job["id"]) for job in jobs],
        idempotency_key=f"build-{uuid.uuid4().hex}",
    )
    assert package["package_status"] == "ready"
    return package, jobs, package_service


def share_service(job_db: Any, storage: FakeObjectStorage) -> PackageSharesService:
    return PackageSharesService(job_db, storage)


def share(
    service: PackageSharesService,
    package_id: int,
    *,
    key: str = "share-1",
    source_workspace_id: str = SOURCE_WS,
    target_workspace_id: str = TARGET_WS,
) -> dict[str, Any]:
    return service.share(
        source_workspace_id,
        package_id,
        target_workspace_id=target_workspace_id,
        idempotency_key=key,
        created_by="user:editor",
    )


def materials(job_db: Any, workspace_id: str = TARGET_WS) -> list[dict[str, Any]]:
    with job_db.read() as conn:
        rows = conn.execute(
            "select * from materials where workspace_id=%s order by created_at, id",
            (workspace_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def share_row(job_db: Any, share_id: str) -> dict[str, Any]:
    with job_db.read() as conn:
        row = conn.execute("select * from package_shares where id=%s", (share_id,)).fetchone()
    assert row is not None
    return dict(row)


def seed_lightweight_package(
    job_db: Any,
    storage: FakeObjectStorage,
    count: int,
    *,
    source_workspace_id: str = SOURCE_WS,
    target_workspace_id: str = TARGET_WS,
    distinct_hashes: bool = False,
    id_prefix: str = "light",
) -> int:
    for workspace_id in (source_workspace_id, target_workspace_id):
        if job_db.get_workspace(workspace_id) is None:
            job_db.create_workspace(workspace_id)
    payload = b"shared-lightweight-payload"
    digest = hashlib.sha256(payload).hexdigest()
    with job_db.write() as conn:
        package_id = int(
            conn.execute(
                "insert into workspace_packages(workspace_id, path, name, job_count, size_bytes,"
                " locked, kind, status, package_manifest_hash)"
                " values (%s, '', 'lightweight', %s, %s, 0, 'immutable', 'ready', %s)"
                " returning id",
                (source_workspace_id, count, len(payload) * count, "f" * 64),
            ).fetchone()["id"]
        )
        job_rows = []
        item_rows = []
        for seq in range(count):
            if distinct_hashes:
                payload = f"{seq:04d}".encode() * 16
                digest = hashlib.sha256(payload).hexdigest()
            job_id = f"{id_prefix}-job-{seq}"
            package_job_id = f"{id_prefix}-package-job-{seq}"
            item_id = f"{id_prefix}-package-item-{seq}"
            key = f"release-packages/{source_workspace_id}/{package_id}/{item_id}/raw"
            storage.objects[key] = payload
            job_rows.append((package_job_id, package_id, seq, job_id, "succeeded"))
            item_rows.append(
                (
                    item_id,
                    package_id,
                    package_job_id,
                    seq,
                    job_id,
                    f"revision-{seq}",
                    "produce",
                    "result.json",
                    f"artifact-version-{seq}",
                    f"{job_id}/result.json",
                    len(payload),
                    digest,
                    key,
                    digest,
                    len(payload),
                    "ready",
                )
            )
        conn.executemany(
            "insert into release_package_jobs(id, package_id, seq, job_id, status)"
            " values (%s, %s, %s, %s, %s)",
            job_rows,
        )
        conn.executemany(
            "insert into release_package_items(id, package_id, package_job_id, seq, job_id,"
            " workflow_revision_id, node_key, artifact_name, artifact_version, entry_path,"
            " source_size_bytes, source_content_hash, storage_key, content_hash, size_bytes, status)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            item_rows,
        )
    return package_id


def seed_single_job_items(
    job_db: Any,
    storage: FakeObjectStorage,
    count: int,
    *,
    source_workspace_id: str = SOURCE_WS,
    target_workspace_id: str = TARGET_WS,
) -> int:
    for workspace_id in (source_workspace_id, target_workspace_id):
        if job_db.get_workspace(workspace_id) is None:
            job_db.create_workspace(workspace_id)
    payload = b"single-job-fanout"
    digest = hashlib.sha256(payload).hexdigest()
    job_id = "single-fanout-job"
    package_job_id = "single-fanout-package-job"
    with job_db.write() as conn:
        package_id = int(
            conn.execute(
                "insert into workspace_packages(workspace_id, path, name, job_count, size_bytes,"
                " locked, kind, status, package_manifest_hash)"
                " values (%s, '', 'single-job-fanout', 1, %s, 0, 'immutable', 'ready', %s)"
                " returning id",
                (source_workspace_id, len(payload) * count, "f" * 64),
            ).fetchone()["id"]
        )
        conn.execute(
            "insert into release_package_jobs(id, package_id, seq, job_id, status)"
            " values (%s, %s, 0, %s, 'succeeded')",
            (package_job_id, package_id, job_id),
        )
        rows = []
        for seq in range(count):
            item_id = f"single-fanout-item-{seq}"
            key = f"release-packages/{source_workspace_id}/{package_id}/{item_id}/raw"
            storage.objects[key] = payload
            rows.append(
                (
                    item_id,
                    package_id,
                    package_job_id,
                    seq,
                    job_id,
                    "revision-single",
                    "produce",
                    f"result-{seq}.json",
                    f"version-{seq}",
                    f"{job_id}/result-{seq}.json",
                    len(payload),
                    digest,
                    key,
                    digest,
                    len(payload),
                    "ready",
                )
            )
        conn.executemany(
            "insert into release_package_items(id, package_id, package_job_id, seq, job_id,"
            " workflow_revision_id, node_key, artifact_name, artifact_version, entry_path,"
            " source_size_bytes, source_content_hash, storage_key, content_hash, size_bytes, status)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            rows,
        )
    return package_id
