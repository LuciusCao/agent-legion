from __future__ import annotations

import hashlib
import json

import pytest

from server.app.jobs.queries.shared_resources.job_bulk_pins import scoped_job_id
from server.app.services.run_batch_feeder import RUN_BATCH_CHUNK_SIZE, RunBatchFeeder
from server.app.services.run_item_client_token import scoped_entity_id
from tests.fakes.storage import FakeObjectStorage
from tests.services.run_expansion.helpers import (
    complete_planning_with_items,
    drain_feeder,
    expansion_service,
    manifest_item,
    preview_items,
    publish_expansion_workflow,
    seed_share,
)


def test_3000_items_use_500_chunks_backpressure_and_crash_replay(
    job_db, settings, monkeypatch
) -> None:
    monkeypatch.setattr(settings.executor_runtime.workflows, "max_items_per_run", 3000)
    storage = FakeObjectStorage()
    receipt, jobs = seed_share(
        job_db,
        settings,
        storage,
        source_workspace_id="scale-source",
        target_workspace_id="scale-target",
    )
    publish_expansion_workflow(job_db, "scale-target")
    service = expansion_service(job_db, settings, storage)
    accepted = service.create_run_async(
        "scale-target",
        workflow_key="scale-target",
        items=[manifest_item(receipt, jobs)],
        created_by="user:test",
    )
    run_id = accepted["run"]["id"]
    batch = job_db.get_run_batch(run_id)
    descriptors = [
        {
            "source_job_id": str(jobs[index % 2]["id"]),
            "params": {"variant": f"v-{index % 3}", "ordinal": index},
        }
        for index in range(3000)
    ]
    complete_planning_with_items(job_db, settings, batch, descriptors)
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    assert feeder.consume_once() is True
    assert job_db.get_run_batch(run_id)["status"] == "awaiting_confirmation"
    service.resume_run_batch("scale-target", run_id)

    pressures = [3000]
    monkeypatch.setattr(
        feeder,
        "_workspace_backlog",
        lambda _workspace_id: pressures.pop(0) if pressures else 0,
    )
    assert feeder.consume_once() is False
    assert job_db.get_run_batch(run_id)["next_index"] == 0
    assert job_db.count_jobs_in_run(run_id) == 0

    observed_chunks = []
    for expected in range(RUN_BATCH_CHUNK_SIZE, 3001, RUN_BATCH_CHUNK_SIZE):
        assert feeder.consume_once() is True
        current = job_db.get_run_batch(run_id)
        assert current["next_index"] == expected
        assert current["jobs_created"] == expected
        observed_chunks.append(expected)
        if expected == RUN_BATCH_CHUNK_SIZE:
            with job_db.write() as conn:
                conn.execute("update run_batches set next_index=0 where run_id=%s", (run_id,))
            assert feeder.consume_once() is True
            replayed = job_db.get_run_batch(run_id)
            assert replayed["next_index"] == RUN_BATCH_CHUNK_SIZE
            assert replayed["jobs_created"] == RUN_BATCH_CHUNK_SIZE
            assert job_db.count_jobs_in_run(run_id) == RUN_BATCH_CHUNK_SIZE

    assert observed_chunks == [500, 1000, 1500, 2000, 2500, 3000]
    assert feeder.consume_once() is False
    completed = job_db.get_run_batch(run_id)
    assert completed["status"] == "completed"
    assert completed["jobs_created"] == 3000
    assert job_db.count_jobs_in_run(run_id) == 3000
    with job_db.read() as conn:
        lineage_count = conn.execute(
            "select count(*) as count from run_item_sources where run_id=%s", (run_id,)
        ).fetchone()["count"]
        distinct_inputs = conn.execute(
            "select count(distinct input_json) as count from jobs where run_id=%s", (run_id,)
        ).fetchone()["count"]
    assert lineage_count == 3000
    assert distinct_inputs == 3000
    payload = json.loads(completed["target_spec_json"])
    assert len(payload["expanded_items"]) == 3000
    assert all("variant" not in item["client_token"] for item in payload["expanded_items"][:3])


@pytest.mark.parametrize("item_count", [501, 3000])
def test_legacy_titles_keep_global_positions_across_all_chunks(
    job_db, settings, monkeypatch, item_count
) -> None:
    monkeypatch.setattr(settings.executor_runtime.workflows, "max_items_per_run", 3000)
    storage = FakeObjectStorage()
    receipt, jobs = seed_share(
        job_db,
        settings,
        storage,
        source_workspace_id="legacy-scale-source",
        target_workspace_id="legacy-scale-target",
    )
    publish_expansion_workflow(job_db, "legacy-scale-target")
    service = expansion_service(job_db, settings, storage)
    accepted = service.create_run_async(
        "legacy-scale-target",
        workflow_key="legacy-scale-target",
        items=[manifest_item(receipt, jobs)],
        created_by="user:test",
    )
    run_id = accepted["run"]["id"]
    batch = job_db.get_run_batch(run_id)
    descriptors = [
        {
            "source_job_id": str(jobs[index % 2]["id"]),
            "params": {"variant": f"v-{index % 3}", "ordinal": index},
        }
        for index in range(item_count)
    ]
    complete_planning_with_items(job_db, settings, batch, descriptors)
    artifact_bytes = json.dumps(
        {"format": "agent-legion-run-items-v1", "items": descriptors}, ensure_ascii=False
    ).encode("utf-8")
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    assert feeder.consume_once() is True
    current = job_db.get_run_batch(run_id)
    payload = json.loads(str(current["target_spec_json"]))
    for item in payload["expanded_items"]:
        item.pop("title", None)
    with job_db.write() as conn:
        conn.execute(
            "update run_batches set target_spec_json=%s where run_id=%s",
            (json.dumps(payload, ensure_ascii=False), run_id),
        )

    preview_titles = {}
    cursor = 0
    while True:
        page = preview_items(service, "legacy-scale-target", run_id, cursor=cursor, limit=500)
        assert page["planning_content_hash"] == hashlib.sha256(artifact_bytes).hexdigest()
        for item in page["items"]:
            position = item["position"]
            preview_titles[position] = f"{item['source_job_id'][-12:]} · item {position + 1}"
            assert item["title"] == preview_titles[position]
        if page["next_cursor"] is None:
            break
        cursor = page["next_cursor"]
    assert len(preview_titles) == item_count
    assert preview_titles[499].endswith(" · item 500")
    assert preview_titles[500].endswith(" · item 501")

    service.resume_run_batch("legacy-scale-target", run_id)
    drain_feeder(feeder)
    with job_db.read() as conn:
        rows = conn.execute(
            "select run_item_sources.job_id, run_item_sources.item_index,"
            " jobs.title, jobs.input_json from run_item_sources"
            " join jobs on jobs.id=run_item_sources.job_id"
            " where run_item_sources.run_id=%s order by run_item_sources.item_index",
            (run_id,),
        ).fetchall()
    assert len(rows) == item_count
    assert job_db.count_jobs_in_run(run_id) == item_count
    actual_titles = {int(row["item_index"]): str(row["title"]) for row in rows}
    assert actual_titles == preview_titles

    boundaries = sorted(
        index
        for index in {0, 1, 498, 499, 500, 501, item_count - 2, item_count - 1}
        if 0 <= index < item_count
    )
    for index in boundaries:
        row = rows[index]
        item = payload["expanded_items"][index]
        assert json.loads(str(row["input_json"]))["params"]["ordinal"] == index
        assert str(row["job_id"]) == scoped_job_id(
            "legacy-scale-target",
            "legacy-scale-target",
            scoped_entity_id(str(item["bundle_id"]), item),
            str(payload.get("job_namespace_hash") or payload.get("resource_pins_hash") or ""),
        )
