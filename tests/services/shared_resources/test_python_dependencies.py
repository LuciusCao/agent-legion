from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from server.app.agent_broker.claim_admission import admit_candidate
from server.app.agent_broker.claim_scan import ScanState, WorkerView
from server.app.agent_broker.shared_resource_claim import shared_resource_claim_block
from server.app.services.job_errors import InvalidOperationError
from server.app.services.quality_replay_setup import QualityReplaySetup
from server.app.services.run_service import RunService
from shared.material_cache import MaterializeError
from shared.protocol import (
    PYTHON_DEPENDENCY_PROTOCOL_VERSION,
    SHARED_RESOURCE_PROTOCOL_VERSION,
)
from tests.services.shared_resources.conftest import SOURCE_WS, TARGET_WS
from tests.services.shared_resources.helpers import create_bundle, create_resource, ready_material
from tests.services.shared_resources.python_dependency_helpers import (
    create_python_job,
    create_python_resource,
    publish_python_definition,
    python_members,
)


def _view(version: int) -> WorkerView:
    return WorkerView(
        runtimes=set(),
        models=set(),
        labels={},
        allowed_workspaces=set(),
        code_capacity=1,
        protocol_version=version,
    )


def _create_run(service, job) -> dict:
    return service.create_run(
        TARGET_WS,
        workflow_key=TARGET_WS,
        items=[json.loads(job["input_json"])],
    )


def test_selection_switchback_replay_revoke_and_mixed_versions_keep_exact_python_pin(
    job_db, settings, shared_service, shared_materials, shared_storage
) -> None:
    resource_id, original, _manifest, definition, first = create_python_job(
        job_db, settings, shared_service, shared_materials, shared_storage
    )
    service = RunService(job_db, settings, materials_service=shared_materials)
    shared_service.select_version(
        TARGET_WS, resource_id, version=2, expected_revision=1, actor_id="editor"
    )
    second = _create_run(service, original)
    shared_service.select_version(
        TARGET_WS, resource_id, version=1, expected_revision=2, actor_id="editor"
    )
    third = _create_run(service, original)

    assert len({first["run"]["id"], second["run"]["id"], third["run"]["id"]}) == 3
    jobs = [job_db.get_job(result["job_ids"][0]) for result in (first, second, third)]
    assert [job_db.get_job_shared_resource_pins(job["id"])[0]["version"] for job in jobs] == [
        1,
        2,
        1,
    ]
    for job in jobs:
        freeze = json.loads(job_db.get_run(job["run_id"])["frozen_pins_json"])["shared_resources"]
        assert freeze["python_dependencies"]["prepare"][resource_id]["imports"] == [
            "tiny_dep",
            "tiny_lib",
        ]

    shared_service.select_version(
        TARGET_WS, resource_id, version=2, expected_revision=3, actor_id="editor"
    )
    shared_service.revoke(SOURCE_WS, resource_id, target_workspace_id=TARGET_WS, actor_id="owner")
    copy_id = QualityReplaySetup(job_db, None).build_copy_job(
        TARGET_WS,
        {"id": "replay-item"},
        original,
        definition,
        definition.nodes["prepare"],
        "replay-python-dependency",
    )
    replay_pin = job_db.get_job_shared_resource_pins(copy_id)[0]
    assert replay_pin["version"] == 1
    replay_run = job_db.get_run(job_db.get_job(copy_id)["run_id"])
    replay_freeze = json.loads(replay_run["frozen_pins_json"])["shared_resources"]
    assert replay_freeze["python_dependencies"]["prepare"][resource_id]["root"] == "python"
    with pytest.raises(InvalidOperationError, match="unavailable or revoked"):
        _create_run(service, original)


def test_concurrent_new_runs_dedup_the_same_python_declaration_and_pin(
    job_db, settings, shared_service, shared_materials, shared_storage
) -> None:
    resource_id = create_python_resource(
        shared_service, shared_materials, shared_storage, with_v2=False
    )
    publish_python_definition(job_db, resource_id)
    item_id = ready_material(shared_materials, shared_storage, TARGET_WS, b"item", "item.txt")
    item = {"type": "material", "material_id": item_id}
    barrier = Barrier(2)

    def create() -> dict:
        service = RunService(job_db, settings, materials_service=shared_materials)
        barrier.wait(timeout=10)
        return service.create_run(TARGET_WS, workflow_key=TARGET_WS, items=[item])

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _index: create(), range(2)))
    assert results[0]["run"]["id"] == results[1]["run"]["id"]
    jobs = job_db.list_jobs(TARGET_WS, run_id=results[0]["run"]["id"])
    assert len(jobs) == 1
    assert job_db.get_job_shared_resource_pins(jobs[0]["id"])[0]["version"] == 1


def test_old_worker_stays_queued_and_v8_descriptor_carries_dependency_without_storage_keys(
    job_db, settings, shared_service, shared_materials, shared_storage
) -> None:
    resource_id, job, manifest, _definition, _created = create_python_job(
        job_db, settings, shared_service, shared_materials, shared_storage, with_v2=False
    )
    selected = {
        "workspace_id": TARGET_WS,
        "job_id": job["id"],
        "node_key": "prepare",
        "kind": "code",
        "manifest_json": json.dumps(manifest),
        "definition_json": "{}",
        "job_definition_snapshot_json": job["workflow_definition_snapshot_json"],
    }
    broker = type("Broker", (), {"is_workspace_paused": None})()
    old_state = ScanState()
    assert (
        admit_candidate(broker, selected, _view(SHARED_RESOURCE_PROTOCOL_VERSION), old_state)
        is None
    )
    assert old_state.skip_reasons["python_dependency_protocol_too_old"] == 1
    assert (
        admit_candidate(broker, selected, _view(PYTHON_DEPENDENCY_PROTOCOL_VERSION), ScanState())
        is not None
    )

    with pytest.raises(MaterializeError, match="Worker protocol v8"):
        shared_resource_claim_block(
            job_db,
            TARGET_WS,
            job,
            manifest,
            storage=shared_storage,
            worker_protocol_version=SHARED_RESOURCE_PROTOCOL_VERSION,
        )
    assert shared_storage.presigned_gets == []
    block = shared_resource_claim_block(
        job_db,
        TARGET_WS,
        job,
        manifest,
        storage=shared_storage,
        worker_protocol_version=PYTHON_DEPENDENCY_PROTOCOL_VERSION,
    )
    pin = block["pins"][0]
    assert pin["resource_id"] == resource_id
    assert pin["python_dependency"] == {
        "root": "python",
        "imports": ["tiny_dep", "tiny_lib"],
    }
    assert "storage_key" not in json.dumps(block)
    assert "grant_id" not in json.dumps(block)


@pytest.mark.parametrize("failure", ["missing", "native"])
def test_invalid_python_resource_is_rejected_during_run_accept(
    failure,
    job_db,
    settings,
    shared_service,
    shared_materials,
    shared_storage,
) -> None:
    members = python_members(42)
    if failure == "missing":
        members = [member for member in members if member[1] != "python/tiny_dep.py"]
    else:
        members.append((b"not really native, but forbidden", "python/tiny_dep/native.so"))
    bundle_id = create_bundle(shared_materials, shared_storage, SOURCE_WS, members)
    resource = create_resource(shared_service, SOURCE_WS, "bundle", bundle_id)
    resource_id = str(resource["id"])
    shared_service.share(SOURCE_WS, resource_id, target_workspace_id=TARGET_WS, actor_id="owner")
    publish_python_definition(job_db, resource_id)
    item_id = ready_material(shared_materials, shared_storage, TARGET_WS, b"item", "item.txt")
    service = RunService(job_db, settings, materials_service=shared_materials)
    with pytest.raises(InvalidOperationError, match="missing import|native or packaged"):
        service.create_run(
            TARGET_WS,
            workflow_key=TARGET_WS,
            items=[{"type": "material", "material_id": item_id}],
        )
    assert job_db.list_jobs(TARGET_WS) == []
