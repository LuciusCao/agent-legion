from __future__ import annotations

import json
from pathlib import Path

from server.app.services.material_bundle_cache import bundle_runtime_block
from server.app.services.material_bundles import MaterialBundlesService
from server.app.services.materials import MaterialsService
from server.app.services.package_shares import PackageSharesService
from tests.fakes.storage import FakeObjectStorage
from tests.services.package_shares.helpers import (
    SOURCE_WS,
    TARGET_WS,
    materials,
    ready_package,
    share,
    share_service,
)


def test_share_publishes_and_materializes_ordinary_target_inputs(
    job_db, settings, tmp_path: Path
) -> None:
    storage = FakeObjectStorage()
    package, jobs, _ = ready_package(job_db, settings, storage, [b"alpha", b"beta"])
    package_items = job_db.list_release_package_items(package["package_id"], ready_only=True)
    service = share_service(job_db, storage)

    receipt = share(service, package["package_id"])

    assert receipt["status"] == "ready"
    assert receipt["generation"] == 1
    assert len(receipt["bundles"]) == 2
    rows = materials(job_db)
    assert len(rows) == 3
    assert all(row["status"] == "ready" and row["object_etag"] for row in rows)
    assert len(storage.copy_calls) == 2
    package_raw_keys = {item["storage_key"] for item in package_items}
    assert {call[0] for call in storage.copy_calls} == package_raw_keys
    assert all(call[0].startswith(f"release-packages/{SOURCE_WS}/") for call in storage.copy_calls)
    assert all(call[1].startswith(f"{TARGET_WS}/") for call in storage.copy_calls)

    for bundle, job in zip(receipt["bundles"], jobs, strict=True):
        assert bundle["source_job_id"] == job["id"]
        block = bundle_runtime_block(
            job_db,
            tmp_path / bundle["id"],
            TARGET_WS,
            {"input_json": {"type": "bundle", "bundle_id": bundle["id"]}},
            storage=storage,
        )
        assert block is not None
        expected = b"alpha" if job is jobs[0] else b"beta"
        assert (Path(block["path"]) / "result.json").read_bytes() == expected

    manifest_row = next(row for row in rows if row["id"] == receipt["manifest_material_id"])
    document = json.loads(storage.objects[manifest_row["storage_key"]])
    assert document["format"] == "agent-legion-package-share-v1"
    assert document["source_package_id"] == package["package_id"]
    assert len(document["jobs"]) == 2
    assert "storage_key" not in json.dumps(document)
    for source in package_items:
        artifact = next(
            row
            for row in rows
            if row["content_hash"] == source["content_hash"]
            and row["content_type"] != "application/json"
        )
        provenance = service.provenance(TARGET_WS, artifact["id"])
        match = next(row for row in provenance if row["source_id"] == source["id"])
        assert match["source_kind"] == "release_package_item"
        assert match["source_version"] == source["artifact_version"]
        assert match["details"]["source_package_id"] == package["package_id"]
        assert match["details"]["source_job_id"] == source["job_id"]
        assert match["details"]["workflow_revision_id"] == source["workflow_revision_id"]
        assert "source_storage_key" not in json.dumps(match)


def test_same_key_never_revives_deleted_targets_and_new_key_is_explicit(job_db, settings) -> None:
    storage = FakeObjectStorage()
    package, _, _ = ready_package(job_db, settings, storage, [b"delete-me"])
    service = share_service(job_db, storage)
    first = share(service, package["package_id"])
    original_objects = len(storage.objects)
    assert share(service, package["package_id"]) == first
    assert len(storage.objects) == original_objects

    bundles = MaterialBundlesService(job_db)
    materials_service = MaterialsService(job_db, storage)
    for bundle in first["bundles"]:
        bundles.delete(TARGET_WS, bundle["id"])
    for row in materials(job_db):
        materials_service.delete(TARGET_WS, row["id"])
    assert materials(job_db) == []

    replay = share(service, package["package_id"])
    assert replay == first
    assert materials(job_db) == []

    second = share(service, package["package_id"], key="explicit-new-share")
    assert second["id"] != first["id"]
    assert second["generation"] == 1
    assert second["status"] == "ready"
    assert len(materials(job_db)) == 2
    assert second["manifest_material_id"] != first["manifest_material_id"]


def test_target_hash_dedup_reuses_ready_identity_and_attaches_provenance(job_db, settings) -> None:
    storage = FakeObjectStorage()
    package, _, _ = ready_package(job_db, settings, storage, [b"already-there"])
    source_item = job_db.list_release_package_items(package["package_id"], ready_only=True)[0]
    target = MaterialsService(job_db, storage)
    presign = target.presign(
        TARGET_WS,
        filename="existing.json",
        size_bytes=len(b"already-there"),
        content_hash=source_item["content_hash"],
    )
    existing_id = presign["material"]["id"]
    storage.objects[
        presign["material"]["storage_key"]
        if "storage_key" in presign["material"]
        else storage.presigned[-1][0]
    ] = b"already-there"
    target.complete(TARGET_WS, existing_id)
    copies_before = list(storage.copy_calls)
    service = share_service(job_db, storage)

    receipt = share(service, package["package_id"])

    assert storage.copy_calls == copies_before
    with job_db.read() as conn:
        member = conn.execute(
            "select material_id from material_bundle_members where bundle_id=%s",
            (receipt["bundles"][0]["id"],),
        ).fetchone()
    assert member["material_id"] == existing_id
    assert len(materials(job_db)) == 2
    provenance = service.provenance(TARGET_WS, existing_id)
    assert provenance[0]["source_id"] == source_item["id"]


def test_source_rerun_and_package_delete_do_not_change_target(
    job_db, settings, tmp_path: Path
) -> None:
    storage = FakeObjectStorage()
    package, jobs, package_service = ready_package(job_db, settings, storage, [b"frozen"])
    service = share_service(job_db, storage)
    receipt = share(service, package["package_id"])
    bundle_id = receipt["bundles"][0]["id"]
    target_rows = materials(job_db)
    target_keys = {row["storage_key"] for row in target_rows}

    from tests.services.artifact_release.release_package_helpers import put_artifact

    put_artifact(job_db, storage, jobs[0], b"rerun-new", attempt="e" * 32)
    package_service.delete_workspace_package(SOURCE_WS, package["package_id"])

    assert share(PackageSharesService(job_db), package["package_id"]) == receipt
    assert all(key in storage.objects for key in target_keys)
    block = bundle_runtime_block(
        job_db,
        tmp_path,
        TARGET_WS,
        {"input_json": {"type": "bundle", "bundle_id": bundle_id}},
        storage=storage,
    )
    assert block is not None
    assert (Path(block["path"]) / "result.json").read_bytes() == b"frozen"
    assert service.get(SOURCE_WS, package["package_id"], receipt["id"]) == receipt
