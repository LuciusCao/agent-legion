from __future__ import annotations

import json

import pytest

from server.app.jobs.queries.package_share_lifecycle import PackageShareLifecycleQueries
from server.app.services.job_errors import ConflictError
from server.app.services.package_shares import PackageSharesService
from server.app.services.run_batch_feeder import RunBatchFeeder
from tests.fakes.storage import FakeObjectStorage
from tests.services.run_expansion.helpers import (
    complete_planning_with_items,
    expansion_service,
    manifest_item,
    publish_expansion_workflow,
    seed_share,
    source_rows,
)

SOURCE = "exp-revoke-source"
TARGET = "exp-revoke-target"


def _revoke(job_db, package_id: int, expected_generation: int = 1) -> None:
    admin = job_db.get_user_credentials("exp-revoke-admin") or job_db.create_user(
        "exp-revoke-admin", role="admin"
    )
    queries = PackageShareLifecycleQueries(job_db)
    operation, _ = queries.create_revoke_operation(
        SOURCE,
        package_id,
        TARGET,
        expected_generation=expected_generation,
        requested_by=str(admin["id"]),
        idempotency_key=f"revoke-{package_id}-{expected_generation}",
        ttl_seconds=3600,
    )
    outcome, _ = queries.confirm_revoke(
        SOURCE,
        package_id,
        str(operation["id"]),
        expected_payload_hash=str(operation["payload_hash"]),
        expected_version=int(operation["version"]),
        confirmation_key=f"confirm-{package_id}-{expected_generation}",
        confirmer=admin,
    )
    assert outcome == "confirmed"


def _accept(job_db, settings, storage):
    receipt, source_jobs = seed_share(
        job_db,
        settings,
        storage,
        source_workspace_id=SOURCE,
        target_workspace_id=TARGET,
        payloads=[b"expansion-revoke-one", b"expansion-revoke-two"],
    )
    publish_expansion_workflow(job_db, TARGET)
    service = expansion_service(job_db, settings, storage)
    accepted = service.create_run_async(
        TARGET,
        workflow_key=TARGET,
        items=[manifest_item(receipt, source_jobs)],
        created_by="user:test",
    )
    batch = job_db.get_run_batch(accepted["run"]["id"])
    return service, receipt, source_jobs, accepted, batch


def test_revoke_rejects_expanded_chunks_and_new_accept_but_preserves_planning(
    job_db, settings
) -> None:
    storage = FakeObjectStorage()
    service, receipt, source_jobs, accepted, batch = _accept(job_db, settings, storage)
    run_id = accepted["run"]["id"]
    planning = job_db.get_job(batch["planning_job_id"])
    assert planning is not None
    freeze = json.loads(job_db.get_run(run_id)["frozen_pins_json"])
    assert len(freeze["package_shares"]["inputs"]) == 5
    assert {item["type"] for item in freeze["package_shares"]["inputs"]} == {
        "material",
        "bundle",
    }
    assert {
        item["id"] for item in freeze["package_shares"]["inputs"] if item["type"] == "bundle"
    } == {bundle["id"] for bundle in receipt["bundles"]}
    assert receipt["manifest_material_id"] in {
        item["id"] for item in freeze["package_shares"]["inputs"] if item["type"] == "material"
    }
    complete_planning_with_items(
        job_db,
        settings,
        batch,
        [{"source_job_id": str(source_jobs[0]["id"]), "params": {"variant": "v-a"}}],
    )
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    assert feeder.consume_once() is True
    assert job_db.get_run_batch(run_id)["status"] == "awaiting_confirmation"
    package_id = int(receipt["source_package_id"])
    _revoke(job_db, package_id)

    assert service.resume_run_batch(TARGET, run_id)["batch"]["status"] == "pending"
    assert feeder.consume_once() is True
    current = job_db.get_run_batch(run_id)
    assert current["status"] == "failed"
    assert "revoked before job insertion" in current["error_message"]
    with job_db.read() as conn:
        expanded = conn.execute("select * from jobs where run_id=%s", (run_id,)).fetchall()
    assert expanded == []
    assert job_db.get_job(planning["id"])["status"] == "paused"

    with pytest.raises(ConflictError, match="ready package share"):
        service.create_run_async(
            TARGET,
            workflow_key=TARGET,
            items=[manifest_item(receipt, source_jobs)],
            created_by="user:test",
        )
    assert [run["id"] for run in service.list_runs(TARGET)] == [run_id]

    explicit = PackageSharesService(job_db, storage).share(
        SOURCE,
        package_id,
        target_workspace_id=TARGET,
        idempotency_key="expansion-explicit-new-share",
        created_by="user:test",
    )
    reaccepted = service.create_run_async(
        TARGET,
        workflow_key=TARGET,
        items=[manifest_item(explicit, source_jobs)],
        created_by="user:test",
    )
    assert reaccepted["run"]["id"] != run_id
    new_freeze = json.loads(job_db.get_run(reaccepted["run"]["id"])["frozen_pins_json"])
    assert {
        pin["target_generation"]
        for item in new_freeze["package_shares"]["inputs"]
        for pin in item["pins"]
    } == {3}


def test_revoked_ready_receipt_still_replays_lineage(job_db, settings, monkeypatch) -> None:
    storage = FakeObjectStorage()
    service, receipt, source_jobs, accepted, batch = _accept(job_db, settings, storage)
    run_id = accepted["run"]["id"]
    complete_planning_with_items(
        job_db,
        settings,
        batch,
        [{"source_job_id": str(source_jobs[0]["id"]), "params": {"variant": "v-a"}}],
    )
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    assert feeder.consume_once() is True
    assert service.resume_run_batch(TARGET, run_id)["batch"]["status"] == "pending"
    original = feeder.expansion.ensure_lineage

    def fail_after_job_commit(_batch, _start, _end):
        raise RuntimeError("injected post-job-commit lineage failure")

    monkeypatch.setattr(feeder.expansion, "ensure_lineage", fail_after_job_commit)
    assert feeder.consume_once() is True
    with job_db.read() as conn:
        jobs = conn.execute("select * from jobs where run_id=%s", (run_id,)).fetchall()
    assert len(jobs) == 1
    assert source_rows(job_db, jobs[0]["id"]) == []

    monkeypatch.setattr(feeder.expansion, "ensure_lineage", original)
    _revoke(job_db, int(receipt["source_package_id"]))
    current = job_db.get_run_batch(run_id)
    original(current, 0, 1)

    lineage = source_rows(job_db, jobs[0]["id"])
    assert len(lineage) == 1
    assert lineage[0]["source_package_id"] == receipt["source_package_id"]
    original(current, 0, 1)
    assert len(source_rows(job_db, jobs[0]["id"])) == 1


def test_manifest_whitespace_uses_canonical_expansion_authorization(job_db, settings) -> None:
    storage = FakeObjectStorage()
    receipt, source_jobs = seed_share(
        job_db,
        settings,
        storage,
        source_workspace_id=SOURCE,
        target_workspace_id=TARGET,
    )
    publish_expansion_workflow(job_db, TARGET)
    service = expansion_service(job_db, settings, storage)
    item = manifest_item(receipt, source_jobs)
    item["material_id"] = f"  {item['material_id']}\t"

    accepted = service.create_run_async(
        TARGET, workflow_key=TARGET, items=[item], created_by="user:test"
    )

    assert accepted["batch"]["status"] == "planning"
    freeze = json.loads(job_db.get_run(accepted["run"]["id"])["frozen_pins_json"])
    assert freeze["package_shares"]["inputs"]
    _revoke(job_db, int(receipt["source_package_id"]))
    with pytest.raises(ConflictError, match="ready package share"):
        service.create_run_async(TARGET, workflow_key=TARGET, items=[item], created_by="user:test")
    assert [run["id"] for run in service.list_runs(TARGET)] == [accepted["run"]["id"]]
