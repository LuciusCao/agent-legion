"""Run submission preflight ends before the accepting/unknown-outcome boundary."""

from __future__ import annotations

import json

import pytest

from server.app.auth import scoped_tokens
from server.app.services.materials import MaterialsService
from server.app.services.run_batch_feeder import RunBatchFeeder
from server.app.services.run_service import RunService
from server.app.services.runtime_profile import profile
from server.app.services.shared_resources.service import SharedResourcesService
from server.app.services.workflow_revisions import WorkflowRevisionService
from server.app.workflows.definition import workflow_definition_from_dict
from tests.fakes.storage import FakeObjectStorage
from tests.services.run_expansion.helpers import (
    complete_planning_with_items,
    manifest_item,
    publish_expansion_workflow,
    seed_share,
)
from tests.services.shared_resources.helpers import create_resource, ready_material

SOURCE = "agent-preflight-source"
TARGET = "agent-preflight-target"


def _scoped(client, job_db, user_id: str):
    token = scoped_tokens.mint_scoped_token(job_db, user_id)
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    return scoped


def _create(scoped, action: dict, key: str):
    return scoped.post(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/action-requests",
        json={"action": action, "idempotency_key": key},
    )


def _confirm(client, request: dict):
    return client.post(
        f"/api/studio-agent/action-requests/{request['id']}/confirm",
        json={
            "expected_payload_hash": request["payload_hash"],
            "expected_version": request["version"],
            "confirmation_key": "preflight-confirm",
        },
    )


def _cancel(client, request: dict):
    return client.post(
        f"/api/studio-agent/action-requests/{request['id']}/cancel",
        json={
            "expected_payload_hash": request["payload_hash"],
            "expected_version": request["version"],
        },
    )


def _setup(client, monkeypatch, *, publish: bool = True):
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
    if publish:
        publish_expansion_workflow(job_db, TARGET)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    return job_db, settings, storage, receipt, jobs, scoped


def _publish_plain(job_db, accepted: list[str], *, resource_id: str = "") -> None:
    raw = {
        "key": TARGET,
        "label": TARGET,
        "nodes": {
            "start": {"type": "start", "accepted_item_types": accepted},
            "prepare": {
                "type": "code",
                "outputs": ["run_items.json"],
                "shared_resources": [resource_id] if resource_id else [],
            },
        },
        "edges": [{"source": "start", "target": "prepare"}],
    }
    WorkflowRevisionService(job_db).publish_workspace_revision(
        TARGET, workflow_definition_from_dict(raw)
    )


def _target_effects(job_db) -> dict[str, int]:
    with job_db.read() as conn:
        return {
            table: int(
                conn.execute(
                    f"select count(*) as n from {table} where workspace_id=%s", (TARGET,)
                ).fetchone()["n"]
            )
            for table in ("runs", "jobs", "run_batches")
        }


def _expire_lease(job_db, request_id: str) -> None:
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request_id,),
        )


def _seed_sync_marker(job_db, run_id: str, created_by: str) -> None:
    with job_db.write() as conn:
        conn.execute(
            "insert into runs(id, workspace_id, source_kind, status, created_by)"
            " values (%s, %s, 'items', 'created', %s)",
            (run_id, TARGET, created_by),
        )


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_missing_revision_returns_pending_with_zero_effects_and_cancel(
    client, monkeypatch, mode: str
) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch, publish=False)
    action = {
        "kind": "run_create",
        "mode": mode,
        "items": [manifest_item(receipt, jobs)],
    }
    request = _create(scoped, action, f"missing-revision-{mode}").json()["request"]
    assert _target_effects(job_db) == {"runs": 0, "jobs": 0, "run_batches": 0}

    rejected = _confirm(client, request)

    assert rejected.status_code == 400, rejected.text
    assert "no active workflow revision" in rejected.text
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "pending"
    assert json.loads(str(current["result_json"])) == {}
    assert _target_effects(job_db) == {"runs": 0, "jobs": 0, "run_batches": 0}
    cancelled = _cancel(client, current)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["request"]["status"] == "cancelled"
    assert _target_effects(job_db) == {"runs": 0, "jobs": 0, "run_batches": 0}


def test_missing_revision_can_retry_successfully_after_publish(client, monkeypatch) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch, publish=False)
    action = {"kind": "run_create", "items": [manifest_item(receipt, jobs)]}
    request = _create(scoped, action, "missing-revision-retry").json()["request"]
    rejected = _confirm(client, request)
    assert rejected.status_code == 400, rejected.text
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "pending"
    assert _target_effects(job_db) == {"runs": 0, "jobs": 0, "run_batches": 0}

    publish_expansion_workflow(job_db, TARGET)
    recovered = _confirm(client, current)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["result"]["batch_status"] == "planning"
    assert _target_effects(job_db) == {"runs": 2, "jobs": 1, "run_batches": 1}
    run_id = recovered.json()["request"]["result"]["run_id"]
    batch = job_db.get_run_batch(run_id)
    assert request["id"] in batch["created_by"]


@pytest.mark.parametrize(
    ("case", "expected_status"),
    [
        ("max_items", 400),
        ("start_item_type", 400),
        ("expansion_cardinality", 400),
        ("node_config", 400),
        ("missing_material", 404),
        ("missing_bundle", 404),
        ("unknown_ref", 400),
        ("missing_share_context", 404),
        ("revoked_resource", 400),
        ("text_empty", 400),
        ("text_filename", 400),
        ("text_utf8_size", 400),
        ("sync_text_storage", 503),
        ("async_text_storage", 503),
    ],
)
def test_submission_preflight_family_returns_pending_and_cancel(
    client, monkeypatch, case: str, expected_status: int
) -> None:
    job_db, settings, storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    action = {"kind": "run_create", "items": [manifest_item(receipt, jobs)]}
    if case == "max_items":
        monkeypatch.setattr(settings.executor_runtime.workflows, "max_items_per_run", 1)
        action["items"] = [*action["items"], *action["items"]]
    elif case == "start_item_type":
        _publish_plain(job_db, ["material"])
        action["items"] = [
            {"type": "ref", "connection_key": "missing-connection", "external_id": "external"}
        ]
    elif case == "expansion_cardinality":
        action["items"] = [*action["items"], *action["items"]]
    elif case == "node_config":
        publish_expansion_workflow(
            job_db,
            TARGET,
            planning_config_schema={
                "properties": {"required_text": {"type": "string"}},
                "required": ["required_text"],
            },
        )
    elif case == "missing_material":
        _publish_plain(job_db, ["material"])
        action["items"] = [{"type": "material", "material_id": "missing-material"}]
    elif case == "missing_bundle":
        _publish_plain(job_db, ["bundle"])
        action["items"] = [{"type": "bundle", "bundle_id": "missing-bundle"}]
    elif case == "unknown_ref":
        _publish_plain(job_db, ["ref"])
        action["items"] = [
            {"type": "ref", "connection_key": "missing-connection", "external_id": "external"}
        ]
    elif case == "missing_share_context":
        action["items"] = [{"type": "material", "material_id": "missing-manifest"}]
    elif case == "revoked_resource":
        _publish_plain(job_db, ["material"], resource_id="missing-resource")
    elif case in {
        "text_empty",
        "text_filename",
        "text_utf8_size",
        "sync_text_storage",
        "async_text_storage",
    }:
        _publish_plain(job_db, ["text"])
        content = "valid text"
        if case == "text_empty":
            content = "   "
        elif case == "text_utf8_size":
            content = "é" * 65536
        action["items"] = [
            {
                "type": "text",
                "content": content,
                "filename": "bad.exe" if case == "text_filename" else "requirements.md",
            }
        ]
        if case in {"sync_text_storage", "async_text_storage"}:
            client.app.state.materials_service.storage = None
        if case == "async_text_storage":
            action["mode"] = "async"
    request = _create(scoped, action, f"preflight-{case}").json()["request"]
    before_objects = dict(storage.objects)

    rejected = _confirm(client, request)

    assert rejected.status_code == expected_status, rejected.text
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "pending"
    assert json.loads(str(current["result_json"])) == {}
    assert _target_effects(job_db) == {"runs": 0, "jobs": 0, "run_batches": 0}
    assert storage.objects == before_objects
    cancelled = _cancel(client, current)
    assert cancelled.status_code == 200, cancelled.text
    assert _target_effects(job_db) == {"runs": 0, "jobs": 0, "run_batches": 0}


def test_async_item_resolution_stays_after_accept(client, monkeypatch) -> None:
    job_db, _settings, _storage, _receipt, _jobs, scoped = _setup(client, monkeypatch)
    _publish_plain(job_db, ["material"])
    action = {
        "kind": "run_create",
        "mode": "async",
        "items": [{"type": "material", "material_id": "missing-material"}],
    }
    request = _create(scoped, action, "async-resolution-after-accept").json()["request"]

    accepted = _confirm(client, request)

    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["request"]["status"] == "confirmed"
    assert accepted.json()["request"]["result"]["batch_status"] == "pending"
    assert _target_effects(job_db) == {"runs": 1, "jobs": 0, "run_batches": 1}


@pytest.mark.parametrize("shared_resource", [False, True], ids=["plain", "shared-pins"])
@pytest.mark.parametrize("drift", [False, True], ids=["all-duplicate", "params-drift"])
def test_candidate_dedup_returns_pending_without_new_effects(
    client, monkeypatch, shared_resource: bool, drift: bool
) -> None:
    job_db, settings, storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    resource_id = ""
    if shared_resource:
        materials = MaterialsService(job_db, storage)
        shared = SharedResourcesService(job_db, storage)
        source_material = ready_material(materials, storage, SOURCE, b"rules", "rules.txt")
        resource = create_resource(shared, SOURCE, "material", source_material)
        resource_id = str(resource["id"])
        shared.share(SOURCE, resource_id, target_workspace_id=TARGET, actor_id="owner")
    _publish_plain(job_db, ["material"], resource_id=resource_id)
    item = {
        "type": "material",
        "material_id": str(receipt["manifest_material_id"]),
        "client_token": "dedup-token",
        "params": {"variant": "a"},
    }
    service = RunService(job_db, settings, materials_service=client.app.state.materials_service)
    service.create_run(TARGET, workflow_key=TARGET, items=[item], created_by="ordinary-seed")
    before = _target_effects(job_db)
    action = {
        "kind": "run_create",
        "items": [{**item, "params": {"variant": "b" if drift else "a"}}],
    }
    request = _create(scoped, action, f"dedup-{shared_resource}-{drift}").json()["request"]

    rejected = _confirm(client, request)

    assert rejected.status_code == 400, rejected.text
    if drift:
        assert "different params" in rejected.text
    else:
        assert "No tasks were resolved" in rejected.text
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "pending"
    assert _target_effects(job_db) == before
    retried = _confirm(client, current)
    assert retried.status_code == 400, retried.text
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "pending"
    assert _target_effects(job_db) == before
    cancelled = _cancel(client, current)
    assert cancelled.status_code == 200, cancelled.text
    assert _target_effects(job_db) == before


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_action_intake_profile_counts_one_submission(client, monkeypatch, mode: str) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    _publish_plain(job_db, ["material"])
    action = {
        "kind": "run_create",
        "mode": mode,
        "items": [manifest_item(receipt, jobs)],
    }
    request = _create(scoped, action, f"profile-{mode}").json()["request"]
    profile.counters.snapshot_and_reset()

    accepted = _confirm(client, request)

    assert accepted.status_code == 200, accepted.text
    deltas = profile.counters.snapshot_and_reset()
    assert deltas["intake_runs"] == 1
    assert deltas["intake_items"] == 1


def test_ordinary_run_service_intake_profile_still_counts_once(client, monkeypatch) -> None:
    job_db, settings, _storage, receipt, jobs, _scoped = _setup(client, monkeypatch)
    _publish_plain(job_db, ["material"])
    service = RunService(job_db, settings, materials_service=client.app.state.materials_service)
    profile.counters.snapshot_and_reset()

    created = service.create_run(
        TARGET,
        workflow_key=TARGET,
        items=[manifest_item(receipt, jobs)],
        created_by="ordinary-profile",
    )

    assert created["created_count"] == 1
    deltas = profile.counters.snapshot_and_reset()
    assert deltas["intake_runs"] == 1
    assert deltas["intake_items"] == 1


def test_direct_sync_expansion_intake_profile_counts_once(client, monkeypatch) -> None:
    job_db, settings, _storage, receipt, jobs, _scoped = _setup(client, monkeypatch)
    service = RunService(job_db, settings, materials_service=client.app.state.materials_service)
    profile.counters.snapshot_and_reset()

    accepted = service.create_run(
        TARGET,
        workflow_key=TARGET,
        items=[manifest_item(receipt, jobs)],
        created_by="direct-expansion-profile",
    )

    assert accepted["batch"]["status"] == "planning"
    assert job_db.get_run_batch(accepted["run"]["id"])["created_by"] == "direct-expansion-profile"
    deltas = profile.counters.snapshot_and_reset()
    assert deltas["intake_runs"] == 1
    assert deltas["intake_items"] == 1


def test_action_expansion_intake_profile_counts_once(client, monkeypatch) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    action = {"kind": "run_create", "items": [manifest_item(receipt, jobs)]}
    request = _create(scoped, action, "action-expansion-profile").json()["request"]
    profile.counters.snapshot_and_reset()

    accepted = _confirm(client, request)

    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["request"]["result"]["batch_status"] == "planning"
    run_id = accepted.json()["request"]["result"]["run_id"]
    assert request["id"] in job_db.get_run_batch(run_id)["created_by"]
    deltas = profile.counters.snapshot_and_reset()
    assert deltas["intake_runs"] == 1
    assert deltas["intake_items"] == 1


def test_sync_marker_ambiguity_stays_confirming_and_cannot_cancel(client, monkeypatch) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    _publish_plain(job_db, ["material"])
    action = {"kind": "run_create", "items": [manifest_item(receipt, jobs)]}
    request = _create(scoped, action, "sync-marker-ambiguity").json()["request"]

    def fail_create(*args, **kwargs):
        raise RuntimeError("accept outcome unknown")

    monkeypatch.setattr(RunService, "create_run", fail_create)
    with pytest.raises(RuntimeError, match="accept outcome unknown"):
        _confirm(client, request)
    row = job_db.get_studio_agent_action_request(request["id"])
    marker = f"user:{row['confirmed_by']}:studio-agent-action:{request['id']}"
    _seed_sync_marker(job_db, "sync-marker-a", marker)
    _seed_sync_marker(job_db, "sync-marker-b", marker)
    before = _target_effects(job_db)
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 409, recovered.text
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "confirming"
    assert json.loads(str(current["result_json"])) == {"accepting": True}
    assert _cancel(client, current).status_code == 409
    assert _target_effects(job_db) == before


@pytest.mark.parametrize("query", ["async", "sync"])
def test_marker_query_failure_stays_confirming(client, monkeypatch, query: str) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    _publish_plain(job_db, ["material"])
    action = {"kind": "run_create", "items": [manifest_item(receipt, jobs)]}
    request = _create(scoped, action, f"marker-query-{query}").json()["request"]

    def fail_create(*args, **kwargs):
        raise RuntimeError("accept outcome unknown")

    def fail_query(*args, **kwargs):
        raise RuntimeError("marker query outcome unknown")

    monkeypatch.setattr(RunService, "create_run", fail_create)
    with pytest.raises(RuntimeError, match="accept outcome unknown"):
        _confirm(client, request)
    method = (
        "get_studio_agent_run_batches_by_created_by"
        if query == "async"
        else "get_studio_agent_runs_by_created_by"
    )
    monkeypatch.setattr(job_db, method, fail_query)
    _expire_lease(job_db, request["id"])

    with pytest.raises(RuntimeError, match="marker query outcome unknown"):
        _confirm(client, request)

    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "confirming"
    assert json.loads(str(current["result_json"])) == {"accepting": True}
    assert _cancel(client, current).status_code == 409
    assert _target_effects(job_db) == {"runs": 0, "jobs": 0, "run_batches": 0}


def test_mark_accepting_failure_stays_confirming_without_result(client, monkeypatch) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    _publish_plain(job_db, ["material"])
    action = {"kind": "run_create", "items": [manifest_item(receipt, jobs)]}
    request = _create(scoped, action, "mark-accepting-failure").json()["request"]

    def fail_mark(*args, **kwargs):
        raise RuntimeError("mark accepting outcome unknown")

    monkeypatch.setattr(job_db, "mark_studio_agent_action_accepting", fail_mark)

    with pytest.raises(RuntimeError, match="mark accepting outcome unknown"):
        _confirm(client, request)

    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "confirming"
    assert json.loads(str(current["result_json"])) == {}
    assert _cancel(client, current).status_code == 409
    assert _target_effects(job_db) == {"runs": 0, "jobs": 0, "run_batches": 0}


def test_resume_recovery_query_failure_preserves_accepted_effect(client, monkeypatch) -> None:
    job_db, settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    create_action = {"kind": "run_create", "items": [manifest_item(receipt, jobs)]}
    create_request = _create(scoped, create_action, "resume-recovery-create").json()["request"]
    created = _confirm(client, create_request)
    assert created.status_code == 200, created.text
    run_id = created.json()["request"]["result"]["run_id"]
    batch = job_db.get_run_batch(run_id)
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
    spec = json.loads(str(batch["target_spec_json"]))
    resume_action = {
        "kind": "run_expansion_resume",
        "run_id": run_id,
        "planning_content_hash": spec["planning_artifact"]["content_hash"],
        "items_total": int(batch["items_total"]),
    }
    request = _create(scoped, resume_action, "resume-recovery-gate").json()["request"]
    original_resolve = job_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("simulated post-resume crash")

    monkeypatch.setattr(job_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="simulated post-resume crash"):
        _confirm(client, request)
    assert job_db.get_run_batch(run_id)["status"] == "pending"
    before = _target_effects(job_db)
    monkeypatch.setattr(job_db, "resolve_studio_agent_action_request", original_resolve)
    original_get_batch = job_db.get_run_batch

    def fail_get_batch(*args, **kwargs):
        raise RuntimeError("resume recovery query failed")

    monkeypatch.setattr(job_db, "get_run_batch", fail_get_batch)
    _expire_lease(job_db, request["id"])
    with pytest.raises(RuntimeError, match="resume recovery query failed"):
        _confirm(client, request)

    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "confirming"
    assert _cancel(client, current).status_code == 409
    assert _target_effects(job_db) == before
    monkeypatch.setattr(job_db, "get_run_batch", original_get_batch)
    _expire_lease(job_db, request["id"])
    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["status"] == "confirmed"
    assert job_db.get_run_batch(run_id)["status"] == "pending"
    assert _target_effects(job_db) == before
