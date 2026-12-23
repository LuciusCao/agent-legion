from __future__ import annotations

import json

import pytest

from server.app.jobs.queries.package_share_lifecycle import PackageShareLifecycleQueries
from server.app.services.materials import MaterialsService
from server.app.services.package_shares import PackageSharesService
from server.app.services.quality_replay_setup import QualityReplaySetup
from server.app.workflows.definition import workflow_definition_from_dict
from tests.fakes.storage import FakeObjectStorage
from tests.services.package_shares.helpers import seed_lightweight_package
from tests.services.run_expansion.helpers import expansion_service, publish_expansion_workflow
from tests.services.shared_resources.helpers import ready_material

SOURCE = "replay-share-source"
TARGET = "replay-share-target"


def _original(job_db, settings):
    storage = FakeObjectStorage()
    package_id = seed_lightweight_package(
        job_db, storage, 1, source_workspace_id=SOURCE, target_workspace_id=TARGET
    )
    receipt = PackageSharesService(job_db, storage).share(
        SOURCE,
        package_id,
        target_workspace_id=TARGET,
        idempotency_key="replay-original-share",
        created_by="user:test",
    )
    with job_db.read() as conn:
        item = conn.execute(
            "select target_material_id from package_share_items"
            " where share_id=%s and item_kind='artifact'",
            (receipt["id"],),
        ).fetchone()
    publish_expansion_workflow(job_db, TARGET, with_expansion=False)
    service = expansion_service(job_db, settings, storage)
    accepted = service.create_run(
        TARGET,
        workflow_key=TARGET,
        items=[{"type": "material", "material_id": item["target_material_id"]}],
    )
    original = job_db.get_job(accepted["job_ids"][0])
    definition = workflow_definition_from_dict(
        json.loads(str(original["workflow_definition_snapshot_json"]))
    )
    return package_id, original, definition


def _revoke(job_db, package_id: int) -> None:
    admin = job_db.get_user_credentials("replay-share-admin") or job_db.create_user(
        "replay-share-admin", role="admin"
    )
    queries = PackageShareLifecycleQueries(job_db)
    operation, _ = queries.create_revoke_operation(
        SOURCE,
        package_id,
        TARGET,
        expected_generation=1,
        requested_by=str(admin["id"]),
        idempotency_key="replay-revoke",
        ttl_seconds=3600,
    )
    outcome, _ = queries.confirm_revoke(
        SOURCE,
        package_id,
        str(operation["id"]),
        expected_payload_hash=str(operation["payload_hash"]),
        expected_version=int(operation["version"]),
        confirmation_key="replay-confirm",
        confirmer=admin,
    )
    assert outcome == "confirmed"


def test_replay_after_revoke_inherits_original_complete_freeze(job_db, settings) -> None:
    package_id, original, definition = _original(job_db, settings)
    original_freeze = json.loads(job_db.get_run(original["run_id"])["frozen_pins_json"])
    _revoke(job_db, package_id)

    copy_job_id = QualityReplaySetup(job_db, None).build_copy_job(
        TARGET,
        {"id": "sample-replay"},
        original,
        definition,
        definition.nodes["consume"],
        "replay-after-revoke",
    )

    copy_job = job_db.get_job(copy_job_id)
    copy_freeze = json.loads(job_db.get_run(copy_job["run_id"])["frozen_pins_json"])
    assert copy_freeze["package_shares"] == original_freeze["package_shares"]
    assert copy_freeze["quality_replay"]["source_job_id"] == original["id"]
    assert json.loads(copy_job["input_json"]) == json.loads(original["input_json"])
    with job_db.read() as conn:
        target = conn.execute(
            "select status, generation from package_share_targets where source_package_id=%s",
            (package_id,),
        ).fetchone()
    assert (target["status"], target["generation"]) == ("revoked", 2)


def test_replay_chunk_rejects_input_that_differs_from_original(job_db, settings) -> None:
    _package_id, original, definition = _original(job_db, settings)
    quality = {
        "replay_id": "forged-replay",
        "item_id": "sample-forged",
        "source_job_id": str(original["id"]),
    }
    replay_run = job_db.create_run(
        TARGET,
        "quality_replay",
        {"quality_replay": quality},
        TARGET,
        frozen_pins={"quality_replay": quality},
    )
    forged_input = json.loads(original["input_json"])
    forged_input["params"] = {"forged": True}
    candidate = {
        "entity_id": "replay-forged-replay",
        "entity_type": str(original["source_type"]),
        "title": "forged replay",
        "stem": "",
        "input": forged_input,
    }
    revision = {
        "id": str(original["workflow_revision_id"]),
        "version": int(original["workflow_version"]),
        "definition_hash": str(original["workflow_definition_hash"]),
        "definition_json": str(original["workflow_definition_snapshot_json"]),
    }

    with pytest.raises(ValueError, match="differs from the original frozen input"):
        job_db.create_jobs_bulk(
            candidates=[candidate],
            workflow_key=TARGET,
            run_id=str(replay_run["id"]),
            node_keys=list(definition.executable_nodes),
            workspace_id=TARGET,
            revision=revision,
        )

    with job_db.read() as conn:
        jobs = conn.execute("select * from jobs where run_id=%s", (replay_run["id"],)).fetchall()
    assert jobs == []


def _mixed_original(job_db, settings):
    storage = FakeObjectStorage()
    package_id = seed_lightweight_package(
        job_db, storage, 1, source_workspace_id=SOURCE, target_workspace_id=TARGET
    )
    receipt = PackageSharesService(job_db, storage).share(
        SOURCE,
        package_id,
        target_workspace_id=TARGET,
        idempotency_key="mixed-replay-share",
        created_by="user:test",
    )
    with job_db.read() as conn:
        item = conn.execute(
            "select target_material_id from package_share_items"
            " where share_id=%s and item_kind='artifact'",
            (receipt["id"],),
        ).fetchone()
    independent_material = ready_material(
        MaterialsService(job_db, storage),
        storage,
        TARGET,
        b"independent-replay-material",
        "independent.txt",
    )
    publish_expansion_workflow(job_db, TARGET, with_expansion=False)
    service = expansion_service(job_db, settings, storage)
    accepted = service.create_run(
        TARGET,
        workflow_key=TARGET,
        items=[
            {"type": "material", "material_id": item["target_material_id"]},
            {"type": "material", "material_id": independent_material},
        ],
    )
    run_id = accepted["run"]["id"]
    originals = [job_db.get_job(job_id) for job_id in accepted["job_ids"]]
    reference = originals[0]
    ref_job = job_db.create_job(
        workflow_key=TARGET,
        source_type="ref",
        source_id="independent-ref",
        run_id=run_id,
        title="independent ref",
        node_keys=["consume"],
        workspace_id=TARGET,
        workflow_revision_id=str(reference["workflow_revision_id"]),
        workflow_version=int(reference["workflow_version"]),
        workflow_definition_hash=str(reference["workflow_definition_hash"]),
        workflow_definition_snapshot_json=str(reference["workflow_definition_snapshot_json"]),
    )
    with job_db.write() as conn:
        conn.execute(
            "update jobs set input_json=%s where id=%s",
            (
                json.dumps(
                    {
                        "type": "ref",
                        "connection_key": "independent-connection",
                        "external_id": "independent-ref",
                    }
                ),
                ref_job["id"],
            ),
        )
    originals.append(job_db.get_job(ref_job["id"]))
    definition = workflow_definition_from_dict(
        json.loads(str(reference["workflow_definition_snapshot_json"]))
    )
    return package_id, run_id, originals, definition


def test_mixed_run_replay_allows_independent_material_and_ref_jobs_after_revoke(
    job_db, settings
) -> None:
    package_id, run_id, originals, definition = _mixed_original(job_db, settings)
    original_freeze = json.loads(job_db.get_run(run_id)["frozen_pins_json"])
    _revoke(job_db, package_id)
    setup = QualityReplaySetup(job_db, None)

    for index, original in enumerate(originals):
        copy_job_id = setup.build_copy_job(
            TARGET,
            {"id": f"mixed-replay-{index}"},
            original,
            definition,
            definition.nodes["consume"],
            f"mixed-replay-{index}",
        )
        copy_job = job_db.get_job(copy_job_id)
        copy_freeze = json.loads(job_db.get_run(copy_job["run_id"])["frozen_pins_json"])
        assert copy_freeze["package_shares"] == original_freeze["package_shares"]
        assert json.loads(copy_job["input_json"]) == json.loads(original["input_json"])
        assert copy_freeze["quality_replay"]["source_job_id"] == original["id"]
