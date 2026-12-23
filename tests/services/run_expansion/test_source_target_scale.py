from __future__ import annotations

import hashlib
import json

from server.app.jobs.queries.shared_resources.job_bulk_pins import scoped_job_id
from server.app.services.package_shares import PackageSharesService
from server.app.services.run_batch_feeder import RUN_BATCH_CHUNK_SIZE, RunBatchFeeder
from server.app.services.run_item_client_token import scoped_entity_id
from tests.fakes.storage import FakeObjectStorage
from tests.services.package_shares.helpers import ready_package
from tests.services.run_expansion.helpers import (
    complete_planning_with_items,
    expansion_service,
    preview_items,
    publish_expansion_workflow,
)

SOURCE_COUNT = 1000
VARIANTS = ("v-a", "v-b", "v-c")
TARGET_COUNT = SOURCE_COUNT * len(VARIANTS)
SOURCE_WS = "scale-1000-source"
TARGET_WS = "scale-3000-target"


def test_one_thousand_shared_sources_expand_to_three_thousand_lineaged_jobs(
    job_db, settings, monkeypatch
) -> None:
    monkeypatch.setattr(settings.executor_runtime.workflows, "max_items_per_run", TARGET_COUNT)
    storage = FakeObjectStorage()
    payloads = [f"independent-source-{index:04d}".encode() for index in range(SOURCE_COUNT)]
    package, source_jobs, _ = ready_package(
        job_db,
        settings,
        storage,
        payloads,
        source_workspace_id=SOURCE_WS,
        target_workspace_id=TARGET_WS,
    )
    package_id = int(package["package_id"])
    source_job_ids = {str(job["id"]) for job in source_jobs}
    assert len(source_jobs) == len(source_job_ids) == SOURCE_COUNT
    with job_db.read() as conn:
        stored_sources = conn.execute(
            "select id, status from jobs where workspace_id=%s", (SOURCE_WS,)
        ).fetchall()
        stored_artifacts = conn.execute(
            "select job_id, content_hash from job_artifacts where job_id=any(%s)",
            (list(source_job_ids),),
        ).fetchall()
        stored_package = conn.execute(
            "select kind, status, package_manifest_hash from workspace_packages where id=%s",
            (package_id,),
        ).fetchone()
    assert {str(row["id"]) for row in stored_sources} == source_job_ids
    assert {str(row["status"]) for row in stored_sources} == {"completed"}
    assert len(stored_artifacts) == SOURCE_COUNT
    expected_hashes = {
        str(job["id"]): hashlib.sha256(payload).hexdigest()
        for job, payload in zip(source_jobs, payloads, strict=True)
    }
    assert {
        str(row["job_id"]): str(row["content_hash"]) for row in stored_artifacts
    } == expected_hashes

    package_items = job_db.list_release_package_items(package_id, ready_only=True)
    assert len(package_items) == SOURCE_COUNT
    assert package["package_status"] == "ready"
    assert stored_package["kind"] == "immutable"
    assert stored_package["status"] == "ready"
    assert stored_package["package_manifest_hash"]
    release_by_job = {str(row["job_id"]): dict(row) for row in package_items}
    assert set(release_by_job) == source_job_ids
    assert len({str(row["artifact_version"]) for row in package_items}) == SOURCE_COUNT
    assert {
        str(row["job_id"]): str(row["content_hash"]) for row in package_items
    } == expected_hashes

    receipt = PackageSharesService(job_db, storage).share(
        SOURCE_WS,
        package_id,
        target_workspace_id=TARGET_WS,
        idempotency_key="scale-1000-share",
        created_by="user:test",
    )
    assert receipt["status"] == "ready"
    assert len(receipt["bundles"]) == SOURCE_COUNT
    bundle_by_job = {str(row["source_job_id"]): dict(row) for row in receipt["bundles"]}
    assert set(bundle_by_job) == source_job_ids
    with job_db.read() as conn:
        manifest_material = conn.execute(
            "select storage_key from materials where id=%s",
            (receipt["manifest_material_id"],),
        ).fetchone()
        shared_items = conn.execute(
            "select package_share_items.*, material_bundle_members.path as member_path"
            " from package_share_items join material_bundle_members on"
            " material_bundle_members.bundle_id=package_share_items.target_bundle_id"
            " and material_bundle_members.material_id=package_share_items.target_material_id"
            " where package_share_items.share_id=%s and package_share_items.generation=%s"
            " and package_share_items.item_kind='artifact'",
            (receipt["id"], receipt["generation"]),
        ).fetchall()
    assert len(shared_items) == SOURCE_COUNT
    shared_by_job = {str(row["source_job_id"]): dict(row) for row in shared_items}
    assert set(shared_by_job) == source_job_ids
    assert {str(row["status"]) for row in shared_items} <= {"ready", "reused"}
    manifest = json.loads(storage.objects[manifest_material["storage_key"]])
    assert manifest["format"] == "agent-legion-package-share-v1"
    assert manifest["source_package_id"] == package_id
    assert len(manifest["jobs"]) == SOURCE_COUNT
    manifest_by_job = {str(row["job_id"]): row for row in manifest["jobs"]}
    assert set(manifest_by_job) == source_job_ids
    for source_job_id in sorted(source_job_ids):
        release = release_by_job[source_job_id]
        bundle = bundle_by_job[source_job_id]
        member = shared_by_job[source_job_id]
        assert str(member["target_bundle_id"]) == str(bundle["id"])
        assert manifest_by_job[source_job_id] == {
            "job_id": source_job_id,
            "bundle_id": str(bundle["id"]),
            "items": [
                {
                    "package_item_id": str(release["id"]),
                    "workflow_revision_id": str(release["workflow_revision_id"]),
                    "node_key": str(release["node_key"]),
                    "artifact_name": str(release["artifact_name"]),
                    "artifact_version": str(release["artifact_version"]),
                    "content_hash": expected_hashes[source_job_id],
                    "size_bytes": int(release["size_bytes"]),
                    "path": str(member["member_path"]),
                }
            ],
        }

    publish_expansion_workflow(job_db, TARGET_WS)
    service = expansion_service(job_db, settings, storage)
    item = {
        "type": "material",
        "material_id": str(receipt["manifest_material_id"]),
        "params": {"source_count": SOURCE_COUNT, "variants": list(VARIANTS)},
    }
    accepted = service.create_run_async(
        TARGET_WS,
        workflow_key=TARGET_WS,
        items=[item],
        created_by="user:test",
    )
    run_id = str(accepted["run"]["id"])
    descriptors = []
    for source_ordinal, manifest_job in enumerate(manifest["jobs"]):
        for variant_ordinal, variant in enumerate(VARIANTS):
            descriptors.append(
                {
                    "source_job_id": str(manifest_job["job_id"]),
                    "params": {
                        "variant": variant,
                        "source_ordinal": source_ordinal,
                        "variant_ordinal": variant_ordinal,
                        "common": {"mode": "lightweight-scale", "enabled": True},
                    },
                    "title": f"源 {source_ordinal + 1:04d} · {variant}",
                }
            )
    assert len(descriptors) == TARGET_COUNT
    assert (
        len({(row["source_job_id"], row["params"]["variant"]) for row in descriptors})
        == TARGET_COUNT
    )
    complete_planning_with_items(job_db, settings, job_db.get_run_batch(run_id), descriptors)
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    assert feeder.consume_once() is True
    awaiting = job_db.get_run_batch(run_id)
    assert awaiting["status"] == "awaiting_confirmation"
    assert awaiting["items_total"] == TARGET_COUNT
    assert awaiting["jobs_created"] == 0

    planning_bytes = json.dumps(
        {"format": "agent-legion-run-items-v1", "items": descriptors}, ensure_ascii=False
    ).encode("utf-8")
    planning_hash = hashlib.sha256(planning_bytes).hexdigest()
    previewed = []
    page_sizes = []
    cursor = 0
    while True:
        page = preview_items(service, TARGET_WS, run_id, cursor=cursor, limit=500)
        assert page["total"] == TARGET_COUNT
        assert page["planning_content_hash"] == planning_hash
        page_sizes.append(len(page["items"]))
        previewed.extend(page["items"])
        if page["next_cursor"] is None:
            break
        cursor = page["next_cursor"]
        assert cursor == len(previewed)
    assert page_sizes == [500] * 6
    assert len(previewed) == TARGET_COUNT
    for position, (preview, descriptor) in enumerate(zip(previewed, descriptors, strict=True)):
        source_job_id = str(descriptor["source_job_id"])
        assert preview == {
            "position": position,
            "source_job_id": source_job_id,
            "bundle_id": str(bundle_by_job[source_job_id]["id"]),
            "params": descriptor["params"],
            "title": descriptor["title"],
        }

    resumed = service.resume_run_batch(TARGET_WS, run_id)
    assert resumed["batch"]["status"] == "pending"
    observed_chunks = []
    for expected in range(RUN_BATCH_CHUNK_SIZE, TARGET_COUNT + 1, RUN_BATCH_CHUNK_SIZE):
        assert feeder.consume_once() is True
        current = job_db.get_run_batch(run_id)
        assert current["next_index"] == expected
        assert current["jobs_created"] == expected
        assert job_db.count_jobs_in_run(run_id) == expected
        observed_chunks.append(expected)
        if expected == RUN_BATCH_CHUNK_SIZE:
            with job_db.write() as conn:
                conn.execute(
                    "update run_batches set next_index=0, jobs_created=0 where run_id=%s",
                    (run_id,),
                )
            assert feeder.consume_once() is True
            replayed = job_db.get_run_batch(run_id)
            assert replayed["next_index"] == RUN_BATCH_CHUNK_SIZE
            assert replayed["jobs_created"] == RUN_BATCH_CHUNK_SIZE
            assert job_db.count_jobs_in_run(run_id) == RUN_BATCH_CHUNK_SIZE
    assert observed_chunks == [500, 1000, 1500, 2000, 2500, 3000]
    assert feeder.consume_once() is False
    completed = job_db.get_run_batch(run_id)
    assert completed["status"] == "completed"
    assert completed["jobs_created"] == TARGET_COUNT
    assert json.loads(str(completed["chunk_errors_json"])) == []

    feeder.expansion.ensure_lineage(completed, 0, TARGET_COUNT)
    replayed = service.create_run_async(
        TARGET_WS,
        workflow_key=TARGET_WS,
        items=[item],
        created_by="user:test",
    )
    assert replayed["run"]["id"] == run_id
    assert replayed["batch"]["status"] == "completed"
    assert job_db.count_jobs_in_run(run_id) == TARGET_COUNT
    assert len(service.list_runs(TARGET_WS)) == 1

    with job_db.read() as conn:
        rows = conn.execute(
            "select jobs.id as job_id, jobs.source_id, jobs.title, jobs.input_json,"
            " run_item_sources.item_index, run_item_sources.source_workspace_id,"
            " run_item_sources.source_package_id, run_item_sources.source_package_item_id,"
            " run_item_sources.source_job_id, run_item_sources.source_workflow_revision_id,"
            " run_item_sources.source_node_key, run_item_sources.source_artifact_name,"
            " run_item_sources.source_artifact_version, run_item_sources.source_content_hash,"
            " run_item_sources.target_bundle_id, run_item_sources.target_material_id,"
            " run_item_sources.target_content_hash, run_item_sources.params_json"
            " from run_item_sources join jobs on jobs.id=run_item_sources.job_id"
            " where run_item_sources.run_id=%s"
            " order by run_item_sources.item_index, run_item_sources.source_package_item_id",
            (run_id,),
        ).fetchall()
    assert len(rows) == TARGET_COUNT
    assert len({str(row["job_id"]) for row in rows}) == TARGET_COUNT
    assert [int(row["item_index"]) for row in rows] == list(range(TARGET_COUNT))
    completed_payload = json.loads(str(completed["target_spec_json"]))
    expanded_items = completed_payload["expanded_items"]
    resource_pins_hash = str(
        completed_payload.get("job_namespace_hash")
        or completed_payload.get("resource_pins_hash")
        or ""
    )
    seen_source_variants = set()
    for position, row in enumerate(rows):
        descriptor = descriptors[position]
        source_job_id = str(descriptor["source_job_id"])
        release = release_by_job[source_job_id]
        bundle = bundle_by_job[source_job_id]
        member = shared_by_job[source_job_id]
        expected_params = descriptor["params"]
        input_doc = json.loads(str(row["input_json"]))
        assert input_doc == {
            "type": "bundle",
            "bundle_id": str(bundle["id"]),
            "params": expected_params,
        }
        assert json.loads(str(row["params_json"])) == expected_params
        assert str(row["title"]) == descriptor["title"]
        assert str(row["source_workspace_id"]) == SOURCE_WS
        assert int(row["source_package_id"]) == package_id
        assert str(row["source_package_item_id"]) == str(release["id"])
        assert str(row["source_job_id"]) == source_job_id
        assert str(row["source_workflow_revision_id"]) == str(release["workflow_revision_id"])
        assert str(row["source_node_key"]) == str(release["node_key"])
        assert str(row["source_artifact_name"]) == str(release["artifact_name"])
        assert str(row["source_artifact_version"]) == str(release["artifact_version"])
        assert str(row["source_content_hash"]) == expected_hashes[source_job_id]
        assert str(row["target_bundle_id"]) == str(bundle["id"])
        assert str(row["target_material_id"]) == str(member["target_material_id"])
        assert str(row["target_content_hash"]) == expected_hashes[source_job_id]
        expected_source_id = scoped_entity_id(str(bundle["id"]), expanded_items[position])
        assert str(row["source_id"]) == expected_source_id
        assert str(row["job_id"]) == scoped_job_id(
            TARGET_WS, TARGET_WS, expected_source_id, resource_pins_hash
        )
        seen_source_variants.add((source_job_id, expected_params["variant"]))
    assert len(seen_source_variants) == TARGET_COUNT
    assert {source_job_id for source_job_id, _ in seen_source_variants} == source_job_ids
