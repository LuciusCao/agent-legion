from __future__ import annotations

import json

import pytest

from server.app.jobs.queries.package_share_lifecycle import PackageShareLifecycleQueries
from server.app.jobs.queries.package_share_run_pins import (
    digest_with_execution_pins,
    execution_job_namespace,
)
from server.app.jobs.queries.run_healing import deterministic_run_id
from server.app.services.job_errors import InvalidOperationError
from server.app.services.materials import MaterialsService
from server.app.services.package_shares import PackageSharesService
from server.app.services.run_batch_feeder import RunBatchFeeder
from server.app.services.run_partial_failure import PartialRunCreationError
from server.app.services.shared_resources.service import SharedResourcesService
from tests.fakes.storage import FakeObjectStorage
from tests.services.package_shares.helpers import seed_lightweight_package
from tests.services.run_expansion.helpers import expansion_service, publish_expansion_workflow
from tests.services.shared_resources.helpers import ready_material

SOURCE = "run-pin-source"
TARGET = "run-pin-target"


def _share(job_db, storage, package_id: int, key: str):
    return PackageSharesService(job_db, storage).share(
        SOURCE,
        package_id,
        target_workspace_id=TARGET,
        idempotency_key=key,
        created_by="user:test",
    )


def _revoke(job_db, package_id: int, expected_generation: int = 1):
    queries = PackageShareLifecycleQueries(job_db)
    admin = job_db.get_user_credentials("run-pin-admin") or job_db.create_user(
        "run-pin-admin", role="admin"
    )
    operation, _ = queries.create_revoke_operation(
        SOURCE,
        package_id,
        TARGET,
        expected_generation=expected_generation,
        requested_by=str(admin["id"]),
        idempotency_key=f"revoke-{package_id}-{expected_generation}",
        ttl_seconds=3600,
    )
    outcome, receipt = queries.confirm_revoke(
        SOURCE,
        package_id,
        str(operation["id"]),
        expected_payload_hash=str(operation["payload_hash"]),
        expected_version=int(operation["version"]),
        confirmation_key=f"confirm-{package_id}-{expected_generation}",
        confirmer=admin,
    )
    assert outcome == "confirmed"
    return receipt


def _artifact_material(job_db, share_id: str) -> str:
    with job_db.read() as conn:
        row = conn.execute(
            "select target_material_id from package_share_items"
            " where share_id=%s and item_kind='artifact'",
            (share_id,),
        ).fetchone()
    assert row is not None
    return str(row["target_material_id"])


def _freeze(job_db, run_id: str):
    run = job_db.get_run(run_id)
    assert run is not None
    return json.loads(str(run["frozen_pins_json"]))


def _jobs(job_db, run_id: str):
    with job_db.read() as conn:
        rows = conn.execute("select * from jobs where run_id=%s", (run_id,)).fetchall()
    return [dict(row) for row in rows]


def _two_shares(job_db, settings):
    storage = FakeObjectStorage()
    first_package = seed_lightweight_package(
        job_db, storage, 1, source_workspace_id=SOURCE, target_workspace_id=TARGET
    )
    second_package = seed_lightweight_package(
        job_db,
        storage,
        1,
        source_workspace_id=SOURCE,
        target_workspace_id=TARGET,
        id_prefix="second-light",
    )
    first = _share(job_db, storage, first_package, "first-share")
    second = _share(job_db, storage, second_package, "second-share")
    assert _artifact_material(job_db, first["id"]) == _artifact_material(job_db, second["id"])
    publish_expansion_workflow(job_db, TARGET, with_expansion=False)
    service = expansion_service(job_db, settings, storage)
    return storage, service, first_package, second_package, first, second


def test_multiple_active_shares_are_or_and_revoked_only_rejects(job_db, settings) -> None:
    _storage, service, first_package, second_package, first, _second = _two_shares(job_db, settings)
    material_id = _artifact_material(job_db, first["id"])
    items = [{"type": "material", "material_id": material_id}]

    accepted = service.create_run(TARGET, workflow_key=TARGET, items=items)
    freeze = _freeze(job_db, accepted["run"]["id"])
    pins = freeze["package_shares"]["inputs"][0]["pins"]
    assert len(pins) == 2
    first_job_id = accepted["job_ids"][0]

    _revoke(job_db, first_package)
    still_allowed = service.create_run(TARGET, workflow_key=TARGET, items=items)
    remaining = _freeze(job_db, still_allowed["run"]["id"])["package_shares"]["inputs"][0]["pins"]
    assert len(remaining) == 1
    assert still_allowed["run"]["id"] != accepted["run"]["id"]
    assert still_allowed["job_ids"][0] != first_job_id

    _revoke(job_db, second_package)
    with pytest.raises(InvalidOperationError, match="revoked or unavailable"):
        service.create_run(TARGET, workflow_key=TARGET, items=items)
    assert len(_jobs(job_db, still_allowed["run"]["id"])) == 1


def test_independent_material_gains_package_namespace_only_after_explicit_share(
    job_db, settings
) -> None:
    storage = FakeObjectStorage()
    job_db.create_workspace(SOURCE)
    job_db.create_workspace(TARGET)
    publish_expansion_workflow(job_db, TARGET, with_expansion=False)
    materials = MaterialsService(job_db, storage)
    payload = b"shared-lightweight-payload"
    material_id = ready_material(materials, storage, TARGET, payload, "independent.json")
    service = expansion_service(job_db, settings, storage)
    items = [{"type": "material", "material_id": material_id}]

    independent = service.create_run(TARGET, workflow_key=TARGET, items=items)
    assert "package_shares" not in _freeze(job_db, independent["run"]["id"])
    package_id = seed_lightweight_package(
        job_db, storage, 1, source_workspace_id=SOURCE, target_workspace_id=TARGET
    )
    receipt = _share(job_db, storage, package_id, "reuse-independent")
    assert _artifact_material(job_db, receipt["id"]) == material_id

    shared = service.create_run(TARGET, workflow_key=TARGET, items=items)
    assert shared["run"]["id"] != independent["run"]["id"]
    assert shared["job_ids"][0] != independent["job_ids"][0]
    freeze = _freeze(job_db, shared["run"]["id"])
    assert freeze["package_shares"]["inputs"][0]["pins"][0]["share_id"] == receipt["id"]
    assert _jobs(job_db, independent["run"]["id"])[0]["status"] == "queued"


def test_later_share_does_not_rescue_revoked_async_accept(job_db, settings) -> None:
    storage = FakeObjectStorage()
    first_package = seed_lightweight_package(
        job_db, storage, 1, source_workspace_id=SOURCE, target_workspace_id=TARGET
    )
    first = _share(job_db, storage, first_package, "async-original")
    material_id = _artifact_material(job_db, first["id"])
    publish_expansion_workflow(job_db, TARGET, with_expansion=False)
    service = expansion_service(job_db, settings, storage)
    accepted = service.create_run_async(
        TARGET,
        workflow_key=TARGET,
        items=[{"type": "material", "material_id": material_id}],
    )
    original_freeze = _freeze(job_db, accepted["run"]["id"])
    assert len(original_freeze["package_shares"]["inputs"][0]["pins"]) == 1

    _revoke(job_db, first_package)
    second_package = seed_lightweight_package(
        job_db,
        storage,
        1,
        source_workspace_id=SOURCE,
        target_workspace_id=TARGET,
        id_prefix="second-light",
    )
    _share(job_db, storage, second_package, "async-later-rescue")
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    assert feeder.consume_once() is True

    batch = job_db.get_run_batch(accepted["run"]["id"])
    assert batch["status"] == "completed"
    assert "revoked before job insertion" in batch["error_message"]
    assert _jobs(job_db, accepted["run"]["id"]) == []
    retried = service.create_run_async(
        TARGET,
        workflow_key=TARGET,
        items=[{"type": "material", "material_id": material_id}],
    )
    assert retried["run"]["id"] != accepted["run"]["id"]


def test_every_package_dependent_input_must_have_an_active_source(job_db, settings) -> None:
    _storage, service, first_package, _second_package, first, _second = _two_shares(
        job_db, settings
    )
    shared_id = _artifact_material(job_db, first["id"])
    independent_id = ready_material(
        service.materials_service,
        service.materials_service.storage,
        TARGET,
        b"independent-other",
        "independent-other.json",
    )
    _revoke(job_db, first_package)
    _revoke(job_db, _second_package)

    with pytest.raises(InvalidOperationError, match="revoked or unavailable"):
        service.create_run(
            TARGET,
            workflow_key=TARGET,
            items=[
                {"type": "material", "material_id": independent_id},
                {"type": "material", "material_id": shared_id},
            ],
        )
    assert service.list_runs(TARGET) == []


def test_revoke_between_sync_chunks_preserves_committed_jobs_and_rejects_next_chunk(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    package_id = seed_lightweight_package(
        job_db, storage, 1, source_workspace_id=SOURCE, target_workspace_id=TARGET
    )
    receipt = _share(job_db, storage, package_id, "chunk-revoke")
    material_id = _artifact_material(job_db, receipt["id"])
    publish_expansion_workflow(job_db, TARGET, with_expansion=False)
    service = expansion_service(job_db, settings, storage)
    items = [
        {"type": "material", "material_id": material_id, "client_token": f"token-{index}"}
        for index in range(251)
    ]

    import server.app.jobs.queries.job_bulk as bulk

    original = bulk.lock_job_mutations_sorted
    calls = 0

    def revoke_before_second_chunk(conn, job_ids):
        nonlocal calls
        calls += 1
        if calls == 2:
            _revoke(job_db, package_id)
        return original(conn, job_ids)

    monkeypatch.setattr(bulk, "lock_job_mutations_sorted", revoke_before_second_chunk)
    with pytest.raises(PartialRunCreationError) as caught:
        service.create_run(TARGET, workflow_key=TARGET, items=items)

    assert caught.value.created_so_far == 250
    run_id = caught.value.run_id
    assert len(_jobs(job_db, run_id)) == 250
    assert job_db.get_run(run_id)["status"] == "failed"


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_whitespace_material_id_uses_canonical_authorization_and_input(
    job_db, settings, mode
) -> None:
    storage = FakeObjectStorage()
    package_id = seed_lightweight_package(
        job_db, storage, 1, source_workspace_id=SOURCE, target_workspace_id=TARGET
    )
    receipt = _share(job_db, storage, package_id, f"canonical-{mode}")
    material_id = _artifact_material(job_db, receipt["id"])
    publish_expansion_workflow(job_db, TARGET, with_expansion=False)
    service = expansion_service(job_db, settings, storage)
    items = [
        {"type": "material", "material_id": f"  {material_id}\t"},
        {"type": "material", "material_id": f"  {material_id}\t"},
    ]

    if mode == "sync":
        accepted = service.create_run(TARGET, workflow_key=TARGET, items=items)
        run_id = accepted["run"]["id"]
    else:
        accepted = service.create_run_async(TARGET, workflow_key=TARGET, items=items)
        run_id = accepted["run"]["id"]
        drain = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
        assert drain.consume_once() is True

    freeze = _freeze(job_db, run_id)
    assert len(freeze["package_shares"]["inputs"]) == 1
    jobs = _jobs(job_db, run_id)
    assert len(jobs) == 1
    assert json.loads(jobs[0]["input_json"]) == {"type": "material", "material_id": material_id}


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_revoked_material_id_cannot_hide_behind_whitespace(job_db, settings, mode) -> None:
    storage = FakeObjectStorage()
    package_id = seed_lightweight_package(
        job_db, storage, 1, source_workspace_id=SOURCE, target_workspace_id=TARGET
    )
    receipt = _share(job_db, storage, package_id, f"canonical-revoked-{mode}")
    material_id = _artifact_material(job_db, receipt["id"])
    publish_expansion_workflow(job_db, TARGET, with_expansion=False)
    service = expansion_service(job_db, settings, storage)
    _revoke(job_db, package_id)

    with pytest.raises(InvalidOperationError, match="revoked or unavailable"):
        if mode == "sync":
            service.create_run(
                TARGET,
                workflow_key=TARGET,
                items=[{"type": "material", "material_id": f"  {material_id}  "}],
            )
        else:
            service.create_run_async(
                TARGET,
                workflow_key=TARGET,
                items=[{"type": "material", "material_id": f"  {material_id}  "}],
            )
    with job_db.read() as conn:
        runs = conn.execute(
            "select count(*) as n from runs where workspace_id=%s", (TARGET,)
        ).fetchone()
        batches = conn.execute(
            "select count(*) as n from run_batches where workspace_id=%s", (TARGET,)
        ).fetchone()
    assert runs["n"] == batches["n"] == 0


def test_unknown_material_id_with_whitespace_keeps_normal_not_found(job_db, settings) -> None:
    storage = FakeObjectStorage()
    job_db.create_workspace(TARGET)
    publish_expansion_workflow(job_db, TARGET, with_expansion=False)
    service = expansion_service(job_db, settings, storage)

    from server.app.services.job_errors import NotFoundError

    with pytest.raises(NotFoundError, match="missing-material"):
        service.create_run(
            TARGET,
            workflow_key=TARGET,
            items=[{"type": "material", "material_id": "  missing-material\t"}],
        )


def test_preflight_combined_namespace_dedups_package_and_shared_inputs(job_db, settings) -> None:
    from server.app.services.run_submission import prepare_run_submission
    from tests.services.shared_resources.helpers import create_resource

    storage = FakeObjectStorage()
    package_id = seed_lightweight_package(
        job_db, storage, 1, source_workspace_id=SOURCE, target_workspace_id=TARGET
    )
    receipt = _share(job_db, storage, package_id, "preflight-combined")
    material_id = _artifact_material(job_db, receipt["id"])
    materials = MaterialsService(job_db, storage)
    source_material = ready_material(materials, storage, SOURCE, b"shared-rules", "rules.txt")
    resource = create_resource(
        SharedResourcesService(job_db, storage), SOURCE, "material", source_material
    )
    resource_id = str(resource["id"])
    SharedResourcesService(job_db, storage).share(
        SOURCE, resource_id, target_workspace_id=TARGET, actor_id="owner"
    )
    publish_expansion_workflow(job_db, TARGET, shared_resource_id=resource_id, with_expansion=False)
    service = expansion_service(job_db, settings, storage)
    item = {"type": "material", "material_id": material_id, "client_token": "combined-token"}
    created = service.create_run(TARGET, workflow_key=TARGET, items=[item])
    before = service.list_runs(TARGET)

    preparation = prepare_run_submission(
        service,
        TARGET,
        workflow_key=TARGET,
        items=[item],
        mode="sync",
        record_intake=False,
        materialize_text=False,
    )

    assert preparation["fresh_candidates"] == []
    assert preparation["job_namespace_hash"] != preparation["resource_pins_hash"]
    assert preparation["job_namespace_hash"].startswith("package-share-v1_")
    assert service.list_runs(TARGET) == before
    assert created["job_ids"]


def test_preflight_new_share_changes_namespace_and_revoke_has_no_side_effect(
    job_db, settings
) -> None:
    from server.app.services.run_submission import prepare_run_submission

    _storage, service, first_package, second_package, first, second = _two_shares(job_db, settings)
    material_id = _artifact_material(job_db, first["id"])
    item = {"type": "material", "material_id": material_id, "client_token": "namespace-token"}
    service.create_run(TARGET, workflow_key=TARGET, items=[item])
    before = service.list_runs(TARGET)

    preparation = prepare_run_submission(
        service,
        TARGET,
        workflow_key=TARGET,
        items=[item],
        mode="sync",
        record_intake=False,
        materialize_text=False,
    )
    assert preparation["fresh_candidates"] == []
    first_namespace = preparation["job_namespace_hash"]

    explicit = _share(
        job_db, service.materials_service.storage, second_package, "namespace-explicit-third"
    )
    third = prepare_run_submission(
        service,
        TARGET,
        workflow_key=TARGET,
        items=[item],
        mode="sync",
        record_intake=False,
        materialize_text=False,
    )
    assert third["fresh_candidates"]
    assert third["job_namespace_hash"] != first_namespace
    assert explicit["id"] != second["id"]

    _revoke(job_db, first_package)
    _revoke(job_db, second_package)
    with pytest.raises(InvalidOperationError, match="revoked or unavailable"):
        prepare_run_submission(
            service,
            TARGET,
            workflow_key=TARGET,
            items=[item],
            mode="sync",
            record_intake=False,
            materialize_text=False,
        )
    assert service.list_runs(TARGET) == before


def _empty_prequery_candidate(job_db, settings):
    storage = FakeObjectStorage()
    job_db.create_workspace(SOURCE)
    job_db.create_workspace(TARGET)
    materials = MaterialsService(job_db, storage)
    material_id = ready_material(
        materials,
        storage,
        TARGET,
        b"shared-lightweight-payload",
        "independent.json",
    )
    package_id = seed_lightweight_package(
        job_db, storage, 1, source_workspace_id=SOURCE, target_workspace_id=TARGET
    )
    publish_expansion_workflow(job_db, TARGET, with_expansion=False)
    service = expansion_service(job_db, settings, storage)
    items = [{"type": "material", "material_id": material_id}]
    freeze = job_db.current_package_share_pins(TARGET, [{"type": "material", "id": material_id}])
    assert freeze["inputs"] == []
    return storage, service, package_id, material_id, items


def _create_run(service, mode: str, items):
    if mode == "sync":
        return service.create_run(TARGET, workflow_key=TARGET, items=items)
    return service.create_run_async(TARGET, workflow_key=TARGET, items=items)


def _after_prequery(monkeypatch, mode: str, action) -> dict:
    from server.app.services import run_batch, run_service

    module, name = (
        (run_service, "accept_resource_run") if mode == "sync" else (run_batch, "accept_items_run")
    )
    original = getattr(module, name)
    observed = {"calls": 0}

    def wrapped(job_db, **kwargs):
        observed["calls"] += 1
        observed["digest_payload"] = dict(kwargs["digest_payload"])
        observed["action_result"] = action()
        return original(job_db, **kwargs)

    monkeypatch.setattr(module, name, wrapped)
    return observed


def _execution_counts(job_db) -> dict[str, int]:
    with job_db.read() as conn:
        return {
            table: int(conn.execute(f"select count(*) as n from {table}").fetchone()["n"])
            for table in ("runs", "jobs", "run_batches")
        }


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_empty_prequery_share_revoked_before_accept_rejects(
    job_db, settings, monkeypatch, mode
) -> None:
    storage, service, package_id, material_id, items = _empty_prequery_candidate(job_db, settings)

    def share_then_revoke():
        receipt = _share(job_db, storage, package_id, f"empty-prequery-revoked-{mode}")
        assert _artifact_material(job_db, receipt["id"]) == material_id
        _revoke(job_db, package_id)
        return receipt

    observed = _after_prequery(monkeypatch, mode, share_then_revoke)
    with pytest.raises(InvalidOperationError, match="revoked or unavailable"):
        _create_run(service, mode, items)

    assert observed["calls"] == 1
    assert _execution_counts(job_db) == {"runs": 0, "jobs": 0, "run_batches": 0}


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_empty_prequery_new_share_drives_accept_freeze_digest_and_run_id(
    job_db, settings, monkeypatch, mode
) -> None:
    storage, service, package_id, material_id, items = _empty_prequery_candidate(job_db, settings)
    independent = _create_run(service, mode, items)
    assert "package_shares" not in _freeze(job_db, independent["run"]["id"])

    observed = _after_prequery(
        monkeypatch,
        mode,
        lambda: _share(job_db, storage, package_id, f"empty-prequery-active-{mode}"),
    )
    accepted = _create_run(service, mode, items)
    run_id = str(accepted["run"]["id"])
    run = job_db.get_run(run_id)
    freeze = _freeze(job_db, run_id)
    package_freeze = freeze["package_shares"]
    receipt = observed["action_result"]

    assert observed["calls"] == 1
    assert run_id != independent["run"]["id"]
    assert package_freeze["inputs"] == [
        {
            "type": "material",
            "id": material_id,
            "pins": [{"share_id": receipt["id"], "target_generation": 1}],
        }
    ]
    assert freeze["job_namespace_hash"] == execution_job_namespace(
        "", str(package_freeze["pins_hash"])
    )
    expected_digest = digest_with_execution_pins(observed["digest_payload"], run)
    assert expected_digest["package_share_pins"] == package_freeze["pins_hash"]
    assert run_id == deterministic_run_id(TARGET, TARGET, "items", expected_digest)
    if mode == "sync":
        assert accepted["job_ids"][0] != independent["job_ids"][0]
    else:
        batch = job_db.get_run_batch(run_id)
        target_spec = json.loads(str(batch["target_spec_json"]))
        assert target_spec["job_namespace_hash"] == freeze["job_namespace_hash"]


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_empty_prequery_independent_input_keeps_legacy_namespace(
    job_db, settings, monkeypatch, mode
) -> None:
    _storage, service, _package_id, _material_id, items = _empty_prequery_candidate(
        job_db, settings
    )
    observed = _after_prequery(monkeypatch, mode, lambda: None)

    accepted = _create_run(service, mode, items)
    run_id = str(accepted["run"]["id"])
    freeze = _freeze(job_db, run_id)

    assert observed["calls"] == 1
    assert "package_shares" not in freeze
    assert "job_namespace_hash" not in freeze
    assert run_id == deterministic_run_id(TARGET, TARGET, "items", observed["digest_payload"])
    if mode == "sync":
        assert len(_jobs(job_db, run_id)) == 1
    else:
        batch = job_db.get_run_batch(run_id)
        target_spec = json.loads(str(batch["target_spec_json"]))
        assert target_spec["resource_pins_hash"] == ""
        assert "job_namespace_hash" not in target_spec


def _duplicate_accept_fixture(job_db, settings, freeze_kind: str):
    from tests.services.shared_resources.helpers import create_resource

    storage = FakeObjectStorage()
    job_db.create_workspace(SOURCE)
    job_db.create_workspace(TARGET)
    shared_resource_id = ""
    if freeze_kind == "package":
        package_id = seed_lightweight_package(
            job_db, storage, 1, source_workspace_id=SOURCE, target_workspace_id=TARGET
        )
        receipt = _share(job_db, storage, package_id, f"duplicate-{freeze_kind}")
        material_id = _artifact_material(job_db, receipt["id"])
    else:
        material_id = ready_material(
            MaterialsService(job_db, storage),
            storage,
            TARGET,
            f"duplicate-{freeze_kind}".encode(),
            "duplicate.json",
        )
    if freeze_kind == "shared":
        source_material = ready_material(
            MaterialsService(job_db, storage),
            storage,
            SOURCE,
            b"duplicate-shared-resource",
            "shared.json",
        )
        resources = SharedResourcesService(job_db, storage)
        resource = create_resource(resources, SOURCE, "material", source_material)
        shared_resource_id = str(resource["id"])
        resources.share(SOURCE, shared_resource_id, target_workspace_id=TARGET, actor_id="owner")
    publish_expansion_workflow(
        job_db, TARGET, shared_resource_id=shared_resource_id, with_expansion=False
    )
    service = expansion_service(job_db, settings, storage)
    return service, [{"type": "material", "material_id": material_id}]


@pytest.mark.parametrize("freeze_kind", ["empty", "shared", "package"])
@pytest.mark.parametrize("count_state", ["aligned", "mismatch"])
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_failed_duplicate_matrix_heals_regardless_of_prior_count(
    job_db, settings, freeze_kind, count_state, mode
) -> None:
    service, items = _duplicate_accept_fixture(job_db, settings, freeze_kind)
    first = _create_run(service, mode, items)
    run_id = str(first["run"]["id"])
    if mode == "async":
        feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
        assert feeder.consume_once() is True
    before_jobs = _jobs(job_db, run_id)
    assert len(before_jobs) == 1
    job_count = len(before_jobs)
    with job_db.write() as conn:
        conn.execute(
            "update runs set status='failed', error_message='partway', created_count=%s where id=%s",
            (job_count if count_state == "aligned" else job_count + 1, run_id),
        )

    retried = _create_run(service, mode, items)
    run = job_db.get_run(run_id)

    assert str(retried["run"]["id"]) == run_id
    assert run["status"] == "created"
    assert run["error_message"] == ""
    assert run["created_count"] == job_count
    assert _jobs(job_db, run_id) == before_jobs
    assert len(service.list_runs(TARGET)) == 1
    if mode == "sync":
        assert retried["created_count"] == 0
        assert retried["job_ids"] == []
        assert retried["skipped_count"] == 1
    else:
        assert retried["batch"]["run_id"] == run_id


def test_successful_independent_sync_duplicate_preserves_run_and_jobs(job_db, settings) -> None:
    service, items = _duplicate_accept_fixture(job_db, settings, "empty")
    first = _create_run(service, "sync", items)
    run_id = str(first["run"]["id"])
    before = job_db.get_run(run_id)
    before_jobs = _jobs(job_db, run_id)

    with pytest.raises(InvalidOperationError, match="No tasks were resolved"):
        _create_run(service, "sync", items)

    after = job_db.get_run(run_id)
    for key in ("status", "error_message", "created_count", "frozen_pins_json"):
        assert after[key] == before[key]
    assert _jobs(job_db, run_id) == before_jobs
    assert len(service.list_runs(TARGET)) == 1
