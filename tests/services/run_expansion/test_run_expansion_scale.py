from __future__ import annotations

import json

from server.app.services.run_batch_feeder import RUN_BATCH_CHUNK_SIZE, RunBatchFeeder
from tests.fakes.storage import FakeObjectStorage
from tests.services.run_expansion.helpers import (
    complete_planning_with_items,
    expansion_service,
    manifest_item,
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
