from __future__ import annotations

import json

import pytest

from server.app.jobs.queries.run_expansion_batches import RunExpansionBatchQueries
from server.app.jobs.queries.shared_resources.job_bulk_pins import scoped_job_id
from server.app.services.materials import MaterialsService
from server.app.services.node_codes import NodeCodeService
from server.app.services.run_batch_feeder import RunBatchFeeder
from server.app.services.shared_resources.service import SharedResourcesService
from server.app.workflows.shared_resources import resource_freeze_from_run, resource_pins_hash
from tests.fakes.storage import FakeObjectStorage
from tests.services.run_expansion.helpers import (
    complete_planning_with_items,
    drain_feeder,
    expansion_service,
    manifest_item,
    publish_expansion_workflow,
    seed_share,
)
from tests.services.shared_resources.conftest import SOURCE_WS, TARGET_WS
from tests.services.shared_resources.helpers import create_resource, ready_material


@pytest.fixture
def shared_storage() -> FakeObjectStorage:
    return FakeObjectStorage()


@pytest.fixture
def shared_materials(job_db, shared_storage) -> MaterialsService:
    for workspace_id in (SOURCE_WS, TARGET_WS):
        if job_db.get_workspace(workspace_id) is None:
            job_db.create_workspace(workspace_id)
    return MaterialsService(job_db, shared_storage)


@pytest.fixture
def shared_service(job_db, shared_storage) -> SharedResourcesService:
    for workspace_id in (SOURCE_WS, TARGET_WS):
        if job_db.get_workspace(workspace_id) is None:
            job_db.create_workspace(workspace_id)
    return SharedResourcesService(job_db, shared_storage)


def _descriptors(jobs):
    return [
        {"source_job_id": str(job["id"]), "params": {"variant": variant, "ordinal": index}}
        for job in jobs
        for index, variant in enumerate(("v-a", "v-b", "v-c"))
    ]


def test_planning_run_inherits_parent_complete_freeze_across_selection_change(
    job_db, settings, shared_service, shared_materials, shared_storage, monkeypatch
) -> None:
    monkeypatch.setattr(settings.executor_runtime.workflows, "custom_nodes_enabled", True)
    source_material = ready_material(
        shared_materials, shared_storage, SOURCE_WS, b"rules-v1", "rules.txt"
    )
    resource = create_resource(shared_service, SOURCE_WS, "material", source_material)
    resource_id = str(resource["id"])
    shared_service.share(SOURCE_WS, resource_id, target_workspace_id=TARGET_WS, actor_id="owner")
    second_material = ready_material(
        shared_materials, shared_storage, SOURCE_WS, b"rules-v2", "rules-v2.txt"
    )
    shared_service.create_version(
        SOURCE_WS,
        resource_id,
        source_type="material",
        source_id=second_material,
        idempotency_key="create-v2",
        created_by="owner",
    )
    receipt, source_jobs = seed_share(
        job_db,
        settings,
        shared_storage,
        source_workspace_id="expansion-shared-package-source",
        target_workspace_id=TARGET_WS,
    )
    publish_expansion_workflow(job_db, TARGET_WS, shared_resource_id=resource_id)
    service = expansion_service(job_db, settings, shared_storage)
    import server.app.services.run_expansion as expansion_module

    original_accept = expansion_module.accept_items_run

    def switch_to_v2_after_parent(*args, **kwargs):
        accepted = original_accept(*args, **kwargs)
        shared_service.select_version(
            TARGET_WS, resource_id, version=2, expected_revision=1, actor_id="editor"
        )
        return accepted

    monkeypatch.setattr(expansion_module, "accept_items_run", switch_to_v2_after_parent)
    accepted = service.create_run_async(
        TARGET_WS,
        workflow_key=TARGET_WS,
        items=[manifest_item(receipt, source_jobs)],
        created_by="user:test",
    )
    run_id = accepted["run"]["id"]
    batch = job_db.get_run_batch(run_id)
    parent_run = job_db.get_run(run_id)
    planning_run = job_db.get_run(str(batch["planning_run_id"]))
    parent_freeze = json.loads(parent_run["frozen_pins_json"])
    parent_hash = resource_pins_hash(resource_freeze_from_run(parent_run))
    v1_manifest = parent_freeze["shared_resources"]["pins"][0]["manifest_hash"]

    assert parent_freeze["shared_resources"]["pins"][0]["version"] == 1
    assert json.loads(planning_run["frozen_pins_json"]) == parent_freeze
    assert json.loads(batch["target_spec_json"])["resource_pins_hash"] == parent_hash
    planning_job = job_db.get_job(str(batch["planning_job_id"]))
    planning_pins = job_db.get_job_shared_resource_pins(str(planning_job["id"]))
    assert len(planning_pins) == 1
    assert planning_pins[0]["version"] == 1
    assert planning_pins[0]["manifest_hash"] == v1_manifest
    job_namespace = json.loads(batch["target_spec_json"])["job_namespace_hash"]
    assert planning_job["id"] == scoped_job_id(
        TARGET_WS, TARGET_WS, str(planning_job["source_id"]), job_namespace
    )

    codes = NodeCodeService(job_db)
    codes.save_draft(TARGET_WS, TARGET_WS, "prepare", "def run():\n    return True\n", "user:test")
    codes.publish(TARGET_WS, TARGET_WS, "prepare")
    monkeypatch.setattr(expansion_module, "accept_items_run", original_accept)
    planning_retry = RunExpansionBatchQueries(job_db).accept_planning_run(
        parent_run, workspace_id=TARGET_WS, workflow_key=TARGET_WS
    )
    assert planning_retry["id"] == batch["planning_run_id"]
    assert json.loads(planning_retry["frozen_pins_json"]) == parent_freeze
    duplicate_batch = job_db.get_run_batch(run_id)
    assert duplicate_batch["planning_job_id"] == batch["planning_job_id"]
    assert json.loads(job_db.get_run(run_id)["frozen_pins_json"]) == parent_freeze
    assert (
        json.loads(job_db.get_run(str(batch["planning_run_id"]))["frozen_pins_json"])
        == parent_freeze
    )

    complete_planning_with_items(job_db, settings, duplicate_batch, _descriptors(source_jobs))
    feeder = RunBatchFeeder(job_db, settings, materials_service=shared_materials)
    assert feeder.consume_once() is True
    assert job_db.get_run_batch(run_id)["status"] == "awaiting_confirmation"
    service.resume_run_batch(TARGET_WS, run_id)
    drain_feeder(feeder)

    with job_db.read() as conn:
        rows = conn.execute("select id, source_id from jobs where run_id=%s", (run_id,)).fetchall()
    assert len(rows) == 6
    for row in rows:
        pins = job_db.get_job_shared_resource_pins(str(row["id"]))
        assert len(pins) == 1
        assert pins[0]["version"] == 1
        assert pins[0]["manifest_hash"] == v1_manifest
        assert row["id"] == scoped_job_id(
            TARGET_WS, TARGET_WS, str(row["source_id"]), job_namespace
        )
    assert (
        json.loads(job_db.get_run(run_id)["frozen_pins_json"])["node_code_versions"]["prepare"][
            "version"
        ]
        == 1
    )
    assert (
        json.loads(job_db.get_run(str(batch["planning_run_id"]))["frozen_pins_json"])[
            "node_code_versions"
        ]["prepare"]["version"]
        == 1
    )
