"""Run create and expansion resume are independent human gates (#1569)."""

from __future__ import annotations

import json
from urllib.parse import quote

import pytest

from server.app.auth import scoped_tokens
from server.app.services.materials import MaterialsService
from server.app.services.run_batch_feeder import RunBatchFeeder
from server.app.services.run_service import RunService
from server.app.services.shared_resources.service import SharedResourcesService
from server.app.services.workflow_revisions import WorkflowRevisionService
from server.app.workflows.definition import workflow_definition_from_dict
from tests.fakes.storage import FakeObjectStorage
from tests.routes.shared_resources.helpers import create_user
from tests.services.run_expansion.helpers import (
    complete_planning_with_items,
    drain_feeder,
    manifest_item,
    publish_expansion_workflow,
    seed_share,
)
from tests.services.shared_resources.helpers import create_resource, ready_material

SOURCE = "agent-run-source"
TARGET = "agent-run-target"
OTHER = "agent-run-other"


def _scoped(client, job_db, user_id: str):
    token = scoped_tokens.mint_scoped_token(job_db, user_id)
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    return scoped


def _confirm(client, request: dict, **overrides):
    body = {
        "expected_payload_hash": request["payload_hash"],
        "expected_version": request["version"],
        "confirmation_key": "confirm-1",
    }
    body.update(overrides)
    return client.post(f"/api/studio-agent/action-requests/{request['id']}/confirm", json=body)


def _create(scoped, action: dict, key: str):
    return scoped.post(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/action-requests",
        json={"action": action, "idempotency_key": key},
    )


def _setup(client, monkeypatch):
    job_db = client.app.state.job_db
    settings = client.app.state.settings
    monkeypatch.setattr(settings.executor_runtime.workflows, "custom_nodes_enabled", True)
    storage = FakeObjectStorage()
    client.app.state.materials_service.storage = storage
    client.app.state.job_artifact_objects.storage = storage
    receipt, jobs = seed_share(
        job_db,
        settings,
        storage,
        source_workspace_id=SOURCE,
        target_workspace_id=TARGET,
    )
    publish_expansion_workflow(job_db, TARGET)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    return job_db, settings, storage, receipt, jobs, scoped


def _publish_plain_shared_workflow(job_db, resource_id: str) -> None:
    raw = {
        "key": TARGET,
        "label": TARGET,
        "nodes": {
            "start": {"type": "start", "accepted_item_types": ["material"]},
            "prepare": {
                "type": "code",
                "outputs": ["run_items.json"],
                "shared_resources": [resource_id],
            },
        },
        "edges": [{"source": "start", "target": "prepare"}],
    }
    WorkflowRevisionService(job_db).publish_workspace_revision(
        TARGET, workflow_definition_from_dict(raw)
    )


def _target_job_count(job_db) -> int:
    with job_db.read() as conn:
        return int(
            conn.execute(
                "select count(*) as n from jobs where workspace_id=%s", (TARGET,)
            ).fetchone()["n"]
        )


def _effect_counts(job_db) -> dict[str, int]:
    with job_db.read() as conn:
        return {
            table: int(conn.execute(f"select count(*) as n from {table}").fetchone()["n"])
            for table in ("runs", "jobs", "run_batches")
        }


def _seed_accepted_identity(
    job_db, run_id: str, workspace_id: str, created_by: str, *, with_batch: bool
) -> None:
    with job_db.write() as conn:
        conn.execute(
            "insert into runs(id, workspace_id, source_kind, status, created_by)"
            " values (%s, %s, 'items', 'created', %s)",
            (run_id, workspace_id, created_by),
        )
        if with_batch:
            conn.execute(
                "insert into run_batches(run_id, workspace_id, status, items_total, created_by)"
                " values (%s, %s, 'planning', 0, %s)",
                (run_id, workspace_id, created_by),
            )


def _accept_async_after_receipt_crash(
    client, job_db, scoped, receipt, jobs, monkeypatch, key: str
) -> tuple[dict, str, dict]:
    request = _create(
        scoped,
        {"kind": "run_create", "mode": "async", "items": [manifest_item(receipt, jobs)]},
        key,
    ).json()["request"]
    original = job_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("simulated async post-accept crash")

    monkeypatch.setattr(job_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="simulated async post-accept crash"):
        _confirm(client, request)
    monkeypatch.setattr(job_db, "resolve_studio_agent_action_request", original)
    row = job_db.get_studio_agent_action_request(request["id"])
    marker = f"user:{row['confirmed_by']}:studio-agent-action:{request['id']}"
    batches = job_db.get_studio_agent_run_batches_by_created_by(TARGET, marker)
    assert len(batches) == 1
    return request, marker, batches[0]


def _expire_action_lease(job_db, request_id: str) -> None:
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request_id,),
        )


def _refuse_run_creation(monkeypatch) -> None:
    def fail_create(*args, **kwargs):
        raise AssertionError("recovery must not accept another run")

    monkeypatch.setattr(RunService, "create_run", fail_create)
    monkeypatch.setattr(RunService, "create_run_async", fail_create)


def test_run_expansion_requires_two_confirmations_and_binds_exact_preview(
    client, monkeypatch
) -> None:
    job_db, settings, storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    before_objects = dict(storage.objects)
    before_jobs = _target_job_count(job_db)
    create_action = {"kind": "run_create", "items": [manifest_item(receipt, jobs)]}

    created = _create(scoped, create_action, "run-create-gate")

    assert created.status_code == 200, created.text
    first_request = created.json()["request"]
    assert first_request["status"] == "pending"
    assert storage.objects == before_objects
    assert _target_job_count(job_db) == before_jobs == 0
    assert job_db.list_runs(TARGET, 100) == []
    assert (
        scoped.post(
            f"/api/workspaces/{TARGET}/runs", json={"items": create_action["items"]}
        ).status_code
        == 403
    )

    first = _confirm(client, first_request)

    assert first.status_code == 200, first.text
    first_result = first.json()["request"]["result"]
    run_id = first_result["run_id"]
    assert first_result["batch_status"] == "planning"
    batch = job_db.get_run_batch(run_id)
    assert batch["planning_job_id"]
    assert _target_job_count(job_db) == 1
    assert job_db.get_job(batch["planning_job_id"])["run_id"] == batch["planning_run_id"]
    assert (
        scoped.get(
            f"/api/studio-agent/tools/target-workspaces/{TARGET}/runs/{run_id}/items"
        ).status_code
        == 409
    )

    complete_planning_with_items(
        job_db,
        settings,
        batch,
        [
            {"source_job_id": str(job["id"]), "params": {"variant": f"v-{index}"}}
            for index, job in enumerate(jobs)
        ],
    )
    feeder = RunBatchFeeder(job_db, settings, materials_service=client.app.state.materials_service)
    assert feeder.consume_once() is True
    batch = job_db.get_run_batch(run_id)
    assert batch["status"] == "awaiting_confirmation"
    assert _target_job_count(job_db) == 1
    planning_job_id = str(batch["planning_job_id"])
    hidden_lineage = [
        scoped.get(f"/api/workspaces/{TARGET}/jobs/{planning_job_id}/input-sources"),
        scoped.get(f"/api/studio-agent/tools/target-workspaces/{TARGET}/jobs/{planning_job_id}"),
        scoped.get(
            f"/api/studio-agent/tools/target-workspaces/{TARGET}/jobs/{planning_job_id}/input-sources"
        ),
        scoped.get(
            f"/api/studio-agent/tools/target-workspaces/{SOURCE}/jobs/{planning_job_id}/input-sources"
        ),
        scoped.get(
            f"/api/studio-agent/tools/target-workspaces/{TARGET}/jobs/{'0' * 32}/input-sources"
        ),
    ]
    for response in hidden_lineage:
        assert response.status_code == 404, response.text
        assert response.json() == {"detail": "Job not found"}

    preview = scoped.get(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/runs/{run_id}/items?limit=1"
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["total"] == len(jobs)
    assert len(preview.json()["items"]) == 1
    assert "target_spec" not in preview.text
    spec = json.loads(str(batch["target_spec_json"]))
    resume_action = {
        "kind": "run_expansion_resume",
        "run_id": run_id,
        "planning_content_hash": spec["planning_artifact"]["content_hash"],
        "items_total": int(batch["items_total"]),
    }
    tampered = _create(scoped, {**resume_action, "items_total": len(jobs) + 1}, "resume-tampered")
    assert tampered.status_code == 409
    assert job_db.get_run_batch(run_id)["status"] == "awaiting_confirmation"

    second_request = _create(scoped, resume_action, "run-resume-gate").json()["request"]
    assert second_request["status"] == "pending"
    assert job_db.get_run_batch(run_id)["status"] == "awaiting_confirmation"
    assert scoped.post(f"/api/workspaces/{TARGET}/runs/{run_id}/resume").status_code == 403
    assert _confirm(client, second_request, expected_payload_hash="0" * 64).status_code == 409
    assert job_db.get_run_batch(run_id)["status"] == "awaiting_confirmation"

    second = _confirm(client, second_request)

    assert second.status_code == 200, second.text
    assert second.json()["request"]["result"]["batch_status"] == "pending"
    assert job_db.get_run_batch(run_id)["status"] == "pending"
    replay = _confirm(client, second_request)
    assert replay.status_code == 200
    assert job_db.get_run_batch(run_id)["next_index"] == 0
    drain_feeder(feeder)
    assert _target_job_count(job_db) == 1 + len(jobs)

    with job_db.read() as conn:
        expanded = conn.execute(
            "select id from jobs where run_id=%s order by id limit 1", (run_id,)
        ).fetchone()
    lineage = scoped.get(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/jobs/{expanded['id']}/input-sources"
    )
    assert lineage.status_code == 200, lineage.text
    assert len(lineage.json()["sources"]) == 1
    assert "storage_key" not in lineage.text
    direct_lineage = scoped.get(f"/api/workspaces/{TARGET}/jobs/{expanded['id']}/input-sources")
    assert direct_lineage.status_code == 200, direct_lineage.text
    assert direct_lineage.json() == lineage.json()
    detail = scoped.get(f"/api/studio-agent/tools/target-workspaces/{TARGET}/jobs/{expanded['id']}")
    assert detail.status_code == 200, detail.text

    _viewer_session, viewer_id = create_user(
        client, "run-lineage-target-viewer", {TARGET: "viewer"}
    )
    viewer = _scoped(client, job_db, viewer_id)
    assert (
        viewer.get(
            f"/api/studio-agent/tools/target-workspaces/{TARGET}/jobs/{expanded['id']}/input-sources"
        ).status_code
        == 200
    )
    source_job_id = lineage.json()["sources"][0]["source_job_id"]
    second_hop = viewer.get(
        f"/api/studio-agent/tools/target-workspaces/{SOURCE}/jobs/{source_job_id}"
    )
    assert second_hop.status_code == 404


def test_run_create_receipt_crash_does_not_duplicate_planning(client, monkeypatch) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    request = _create(
        scoped,
        {"kind": "run_create", "items": [manifest_item(receipt, jobs)]},
        "run-create-crash",
    ).json()["request"]
    app_db = client.app.state.job_db
    original = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("simulated post-planning crash")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    try:
        _confirm(client, request)
    except RuntimeError as exc:
        assert str(exc) == "simulated post-planning crash"
    else:
        raise AssertionError("post-planning crash was not injected")
    before_run_ids = {row["id"] for row in job_db.list_runs(TARGET, 100, include_internal=True)}
    assert len(before_run_ids) == 2
    assert _target_job_count(job_db) == 1
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original)
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["result"]["batch_status"] == "planning"
    assert {
        row["id"] for row in job_db.list_runs(TARGET, 100, include_internal=True)
    } == before_run_ids
    assert _target_job_count(job_db) == 1


def test_duplicate_async_acceptance_marker_stays_confirming_without_effects(
    client, monkeypatch
) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    request, marker, _batch = _accept_async_after_receipt_crash(
        client, job_db, scoped, receipt, jobs, monkeypatch, "duplicate-async-marker"
    )
    _seed_accepted_identity(job_db, "duplicate-async-run", TARGET, marker, with_batch=True)
    _seed_accepted_identity(job_db, "sync-fallback-run", TARGET, marker, with_batch=False)
    before = _effect_counts(job_db)
    _expire_action_lease(job_db, request["id"])
    _refuse_run_creation(monkeypatch)

    recovered = _confirm(client, request)

    assert recovered.status_code == 409, recovered.text
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "confirming"
    assert json.loads(str(current["result_json"])) == {"accepting": True}
    assert _effect_counts(job_db) == before


def test_async_marker_recovery_scopes_identity_and_precedes_sync(client, monkeypatch) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    request, marker, batch = _accept_async_after_receipt_crash(
        client, job_db, scoped, receipt, jobs, monkeypatch, "scoped-async-marker"
    )
    job_db.create_workspace(OTHER, workspace_id=OTHER)
    other_request = marker.replace(request["id"], "other-request")
    other_user = f"user:other-user:studio-agent-action:{request['id']}"
    for label, workspace_id, noise_marker in (
        ("request", TARGET, other_request),
        ("user", TARGET, other_user),
        ("workspace", OTHER, marker),
    ):
        for index in range(2):
            _seed_accepted_identity(
                job_db,
                f"noise-{label}-{index}",
                workspace_id,
                noise_marker,
                with_batch=True,
            )
    for index in range(2):
        _seed_accepted_identity(job_db, f"sync-fallback-{index}", TARGET, marker, with_batch=False)
    before = _effect_counts(job_db)
    _expire_action_lease(job_db, request["id"])
    _refuse_run_creation(monkeypatch)

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    result = recovered.json()["request"]["result"]
    assert result["run_id"] == batch["run_id"]
    assert result["batch_status"] == batch["status"]
    assert result["items_total"] == batch["items_total"]
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirmed"
    assert _effect_counts(job_db) == before


def test_shared_resource_switch_between_gates_keeps_parent_planning_and_jobs_on_v1(
    client, monkeypatch
) -> None:
    job_db, settings, storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    materials = MaterialsService(job_db, storage)
    shared = SharedResourcesService(job_db, storage)
    source_material = ready_material(materials, storage, SOURCE, b"rules-v1", "rules-v1.txt")
    resource = create_resource(shared, SOURCE, "material", source_material)
    resource_id = str(resource["id"])
    shared.share(SOURCE, resource_id, target_workspace_id=TARGET, actor_id="owner")
    second_material = ready_material(materials, storage, SOURCE, b"rules-v2", "rules-v2.txt")
    shared.create_version(
        SOURCE,
        resource_id,
        source_type="material",
        source_id=second_material,
        idempotency_key="action-gates-create-v2",
        created_by="owner",
    )
    publish_expansion_workflow(job_db, TARGET, shared_resource_id=resource_id)
    first_request = _create(
        scoped,
        {"kind": "run_create", "items": [manifest_item(receipt, jobs)]},
        "run-create-shared-freeze",
    ).json()["request"]

    first = _confirm(client, first_request)

    assert first.status_code == 200, first.text
    run_id = first.json()["request"]["result"]["run_id"]
    batch = job_db.get_run_batch(run_id)
    parent_run = job_db.get_run(run_id)
    planning_run = job_db.get_run(str(batch["planning_run_id"]))
    parent_freeze = json.loads(str(parent_run["frozen_pins_json"]))
    assert parent_freeze["shared_resources"]["pins"][0]["version"] == 1
    assert json.loads(str(planning_run["frozen_pins_json"])) == parent_freeze
    v1_manifest = parent_freeze["shared_resources"]["pins"][0]["manifest_hash"]
    complete_planning_with_items(
        job_db,
        settings,
        batch,
        [{"source_job_id": str(job["id"])} for job in jobs],
    )
    feeder = RunBatchFeeder(job_db, settings, materials_service=client.app.state.materials_service)
    assert feeder.consume_once() is True
    batch = job_db.get_run_batch(run_id)
    assert batch["status"] == "awaiting_confirmation"
    shared.select_version(TARGET, resource_id, version=2, expected_revision=1, actor_id="editor")
    spec = json.loads(str(batch["target_spec_json"]))
    second_request = _create(
        scoped,
        {
            "kind": "run_expansion_resume",
            "run_id": run_id,
            "planning_content_hash": spec["planning_artifact"]["content_hash"],
            "items_total": int(batch["items_total"]),
        },
        "run-resume-shared-freeze",
    ).json()["request"]

    second = _confirm(client, second_request)

    assert second.status_code == 200, second.text
    drain_feeder(feeder)
    with job_db.read() as conn:
        rows = conn.execute("select id from jobs where run_id=%s", (run_id,)).fetchall()
    assert len(rows) == len(jobs)
    for row in rows:
        pins = job_db.get_job_shared_resource_pins(str(row["id"]))
        assert len(pins) == 1
        assert pins[0]["version"] == 1
        assert pins[0]["manifest_hash"] == v1_manifest
    assert json.loads(str(job_db.get_run(run_id)["frozen_pins_json"])) == parent_freeze
    assert json.loads(str(planning_run["frozen_pins_json"])) == parent_freeze


def test_run_create_recovery_after_resource_switch_reuses_original_parent(
    client, monkeypatch
) -> None:
    job_db, _settings, storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    materials = MaterialsService(job_db, storage)
    shared = SharedResourcesService(job_db, storage)
    source_material = ready_material(materials, storage, SOURCE, b"rules-v1", "rules-v1.txt")
    resource = create_resource(shared, SOURCE, "material", source_material)
    resource_id = str(resource["id"])
    shared.share(SOURCE, resource_id, target_workspace_id=TARGET, actor_id="owner")
    second_material = ready_material(materials, storage, SOURCE, b"rules-v2", "rules-v2.txt")
    shared.create_version(
        SOURCE,
        resource_id,
        source_type="material",
        source_id=second_material,
        idempotency_key="action-recovery-create-v2",
        created_by="owner",
    )
    publish_expansion_workflow(job_db, TARGET, shared_resource_id=resource_id)
    request = _create(
        scoped,
        {"kind": "run_create", "items": [manifest_item(receipt, jobs)]},
        "run-create-resource-recovery",
    ).json()["request"]
    app_db = client.app.state.job_db
    original = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("simulated post-planning resource-switch crash")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    try:
        _confirm(client, request)
    except RuntimeError as exc:
        assert str(exc) == "simulated post-planning resource-switch crash"
    else:
        raise AssertionError("post-planning crash was not injected")
    before_run_ids = {row["id"] for row in job_db.list_runs(TARGET, 100, include_internal=True)}
    assert len(before_run_ids) == 2
    shared.select_version(TARGET, resource_id, version=2, expected_revision=1, actor_id="editor")
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original)
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    result = recovered.json()["request"]["result"]
    assert result["run_id"] in before_run_ids
    assert {
        row["id"] for row in job_db.list_runs(TARGET, 100, include_internal=True)
    } == before_run_ids
    batch = job_db.get_run_batch(result["run_id"])
    parent_freeze = json.loads(str(job_db.get_run(result["run_id"])["frozen_pins_json"]))
    assert parent_freeze["shared_resources"]["pins"][0]["version"] == 1
    assert (
        json.loads(str(job_db.get_run(str(batch["planning_run_id"]))["frozen_pins_json"]))
        == parent_freeze
    )


def test_sync_recovery_uses_actual_accepted_identity_across_three_pin_versions(
    client, monkeypatch
) -> None:
    job_db, _settings, storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    materials = MaterialsService(job_db, storage)
    shared = SharedResourcesService(job_db, storage)
    source_material = ready_material(materials, storage, SOURCE, b"rules-v1", "rules-v1.txt")
    resource = create_resource(shared, SOURCE, "material", source_material)
    resource_id = str(resource["id"])
    shared.share(SOURCE, resource_id, target_workspace_id=TARGET, actor_id="owner")
    for version, payload in ((2, b"rules-v2"), (3, b"rules-v3")):
        material_id = ready_material(materials, storage, SOURCE, payload, f"rules-v{version}.txt")
        shared.create_version(
            SOURCE,
            resource_id,
            source_type="material",
            source_id=material_id,
            idempotency_key=f"action-recovery-create-v{version}",
            created_by="owner",
        )
    _publish_plain_shared_workflow(job_db, resource_id)
    request = _create(
        scoped,
        {"kind": "run_create", "items": [manifest_item(receipt, jobs)]},
        "sync-run-three-pins",
    ).json()["request"]
    original_create = RunService.create_run

    def accept_v2(self, *args, **kwargs):
        shared.select_version(
            TARGET, resource_id, version=2, expected_revision=1, actor_id="editor"
        )
        return original_create(self, *args, **kwargs)

    app_db = client.app.state.job_db
    original_resolve = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("simulated post-accept crash")

    monkeypatch.setattr(RunService, "create_run", accept_v2)
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    try:
        _confirm(client, request)
    except RuntimeError as exc:
        assert str(exc) == "simulated post-accept crash"
    else:
        raise AssertionError("post-accept crash was not injected")
    accepted_run_ids = {row["id"] for row in job_db.list_runs(TARGET, 100)}
    assert len(accepted_run_ids) == 1
    accepted_run_id = next(iter(accepted_run_ids))
    accepted_run = job_db.get_run(accepted_run_id)
    assert (
        json.loads(str(accepted_run["frozen_pins_json"]))["shared_resources"]["pins"][0]["version"]
        == 2
    )
    assert request["id"] in accepted_run["created_by"]
    accepted_job_count = _target_job_count(job_db)
    assert accepted_job_count == 1
    shared.select_version(TARGET, resource_id, version=3, expected_revision=2, actor_id="editor")
    monkeypatch.setattr(RunService, "create_run", original_create)
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original_resolve)
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["result"]["run_id"] == accepted_run_id
    assert {row["id"] for row in job_db.list_runs(TARGET, 100)} == accepted_run_ids
    assert _target_job_count(job_db) == accepted_job_count


def test_unknown_sync_acceptance_never_retargets_a_new_pin(client, monkeypatch) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    request = _create(
        scoped,
        {"kind": "run_create", "items": [manifest_item(receipt, jobs)]},
        "sync-run-unknown-acceptance",
    ).json()["request"]

    def fail_create(*args, **kwargs):
        raise RuntimeError("accept outcome unknown")

    monkeypatch.setattr(RunService, "create_run", fail_create)
    with job_db.write() as conn:
        initial_runs = conn.execute("select count(*) as n from runs").fetchone()["n"]
    with pytest.raises(RuntimeError, match="accept outcome unknown"):
        _confirm(client, request)
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )

    recovered = _confirm(client, request)

    assert recovered.status_code == 409
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "confirming"
    cancelled = client.post(
        f"/api/studio-agent/action-requests/{request['id']}/cancel",
        json={
            "expected_payload_hash": request["payload_hash"],
            "expected_version": current["version"],
        },
    )
    assert cancelled.status_code == 409, cancelled.text
    _expire_action_lease(job_db, request["id"])
    retried = _confirm(client, {**request, "version": current["version"]})
    assert retried.status_code == 409, retried.text
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from runs").fetchone()["n"] == initial_runs


def test_sync_run_create_recovery_uses_actual_identity_after_resource_switch(
    client, monkeypatch
) -> None:
    job_db, _settings, storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    materials = MaterialsService(job_db, storage)
    shared = SharedResourcesService(job_db, storage)
    source_material = ready_material(materials, storage, SOURCE, b"rules-v1", "rules-v1.txt")
    resource = create_resource(shared, SOURCE, "material", source_material)
    resource_id = str(resource["id"])
    shared.share(SOURCE, resource_id, target_workspace_id=TARGET, actor_id="owner")
    second_material = ready_material(materials, storage, SOURCE, b"rules-v2", "rules-v2.txt")
    shared.create_version(
        SOURCE,
        resource_id,
        source_type="material",
        source_id=second_material,
        idempotency_key="action-sync-recovery-create-v2",
        created_by="owner",
    )
    _publish_plain_shared_workflow(job_db, resource_id)
    request = _create(
        scoped,
        {"kind": "run_create", "items": [manifest_item(receipt, jobs)]},
        "sync-run-create-recovery",
    ).json()["request"]
    app_db = client.app.state.job_db
    original = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("simulated post-sync-run crash")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    try:
        _confirm(client, request)
    except RuntimeError as exc:
        assert str(exc) == "simulated post-sync-run crash"
    else:
        raise AssertionError("post-sync-run crash was not injected")
    before_run_ids = {row["id"] for row in job_db.list_runs(TARGET, 100)}
    assert len(before_run_ids) == 1
    assert _target_job_count(job_db) == 1
    shared.select_version(TARGET, resource_id, version=2, expected_revision=1, actor_id="editor")
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original)
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request["id"],),
        )

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["result"]["run_id"] in before_run_ids
    assert {row["id"] for row in job_db.list_runs(TARGET, 100)} == before_run_ids
    assert _target_job_count(job_db) == 1
    run = job_db.get_run(recovered.json()["request"]["result"]["run_id"])
    assert json.loads(str(run["frozen_pins_json"]))["shared_resources"]["pins"][0]["version"] == 1


def test_preview_and_lineage_malformed_ids_are_404_not_data_errors(client, job_db) -> None:
    job_db.create_workspace(TARGET, workspace_id=TARGET)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    malformed = quote("bad\x00id", safe="")
    preview = scoped.get(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/runs/{malformed}/items"
    )
    lineage = scoped.get(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/jobs/{malformed}/input-sources"
    )
    assert preview.status_code == lineage.status_code == 404
    assert "DataError" not in preview.text + lineage.text
    assert "500" not in preview.text + lineage.text
