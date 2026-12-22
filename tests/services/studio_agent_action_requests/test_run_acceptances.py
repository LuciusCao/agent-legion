"""Accepted-run associations survive idempotent existing batches and resets."""

from __future__ import annotations

import json

import pytest

from server.app.auth import scoped_tokens
from server.app.jobs.queries import studio_agent_async_reset
from server.app.jobs.queries.run_expansion_batches import RunExpansionBatchQueries
from server.app.services.run_batch_feeder import RunBatchFeeder
from server.app.services.run_service import RunService
from server.app.services.workflow_revisions import WorkflowRevisionService
from server.app.workflows.definition import workflow_definition_from_dict
from tests.fakes.storage import FakeObjectStorage
from tests.services.run_expansion.helpers import (
    complete_planning_with_items,
    fail_expansion_node,
    manifest_item,
    publish_expansion_workflow,
    seed_share,
)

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


def _acceptance_request_ids(job_db, run_id: str) -> set[str]:
    with job_db.read() as conn:
        rows = conn.execute(
            "select request_id from studio_agent_action_run_acceptances where run_id=%s",
            (run_id,),
        ).fetchall()
    return {str(row["request_id"]) for row in rows}


def _crash_receipt(job_db, monkeypatch, message: str) -> None:
    def crash_resolve(*args, **kwargs):
        raise RuntimeError(message)

    monkeypatch.setattr(job_db, "resolve_studio_agent_action_request", crash_resolve)


def _restore_receipt(job_db, monkeypatch, original) -> None:
    monkeypatch.setattr(job_db, "resolve_studio_agent_action_request", original)


def test_expansion_existing_batch_recovers_original_and_new_requests(client, monkeypatch) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    original_resolve = job_db.resolve_studio_agent_action_request
    first = _create(
        scoped,
        {"kind": "run_create", "items": [manifest_item(receipt, jobs)]},
        "acceptance-expansion-first",
    ).json()["request"]
    _crash_receipt(job_db, monkeypatch, "first expansion receipt crash")
    with pytest.raises(RuntimeError, match="first expansion receipt crash"):
        _confirm(client, first)
    _restore_receipt(job_db, monkeypatch, original_resolve)
    _expire_lease(job_db, first["id"])
    first_recovered = _confirm(client, first)
    assert first_recovered.status_code == 200, first_recovered.text
    run_id = first_recovered.json()["request"]["result"]["run_id"]
    before = _target_effects(job_db)

    second = _create(
        scoped,
        {"kind": "run_create", "items": [manifest_item(receipt, jobs)]},
        "acceptance-expansion-second",
    ).json()["request"]
    _crash_receipt(job_db, monkeypatch, "second expansion receipt crash")
    with pytest.raises(RuntimeError, match="second expansion receipt crash"):
        _confirm(client, second)
    assert job_db.get_studio_agent_action_request(second["id"])["status"] == "confirming"
    _restore_receipt(job_db, monkeypatch, original_resolve)
    _expire_lease(job_db, second["id"])

    recovered = _confirm(client, second)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["result"]["run_id"] == run_id
    assert _target_effects(job_db) == before
    assert _acceptance_request_ids(job_db, run_id) == {first["id"], second["id"]}
    batch = job_db.get_run_batch(run_id)
    assert first["id"] in batch["created_by"]
    assert second["id"] not in batch["created_by"]


def test_stale_planning_reset_does_not_record_action_acceptance(client, monkeypatch) -> None:
    job_db, settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    action = {"kind": "run_create", "items": [manifest_item(receipt, jobs)]}
    first = _create(scoped, action, "acceptance-planning-reset-first").json()["request"]
    accepted = _confirm(client, first)
    assert accepted.status_code == 200, accepted.text
    run_id = accepted.json()["request"]["result"]["run_id"]
    second = _create(scoped, action, "acceptance-planning-reset-stale").json()["request"]
    service = RunService(job_db, settings, materials_service=client.app.state.materials_service)
    feeder = RunBatchFeeder(job_db, settings, materials_service=client.app.state.materials_service)

    def fail_current_planning() -> None:
        batch = job_db.get_run_batch(run_id)
        planning = job_db.get_job(str(batch["planning_job_id"]))
        fail_expansion_node(job_db, planning, "prepare", "planning reset acceptance failure")
        assert feeder.consume_once() is True
        assert job_db.get_run_batch(run_id)["status"] == "failed"

    fail_current_planning()
    service.create_run_async(
        TARGET,
        workflow_key=TARGET,
        items=action["items"],
        created_by="user:test",
    )
    assert (
        json.loads(str(job_db.get_run_batch(run_id)["target_spec_json"]))["planning_attempt"] == 2
    )
    fail_current_planning()
    before_batch = job_db.get_run_batch(run_id)
    before_run = job_db.get_run(run_id)
    stale_spec = json.loads(str(before_batch["target_spec_json"]))
    stale_spec["planning_attempt"] = 2
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    stale_marker = f"user:{admin_id}:studio-agent-action:{second['id']}"

    stale = RunExpansionBatchQueries(job_db).reset(
        run_id,
        target_spec=stale_spec,
        items_total=0,
        restart_planning=True,
        observed_planning_attempt=1,
        created_by=stale_marker,
    )

    assert stale is None
    assert job_db.get_run_batch(run_id) == before_batch
    assert job_db.get_run(run_id) == before_run
    assert _acceptance_request_ids(job_db, run_id) == {first["id"]}

    fresh = service.create_run_async(
        TARGET,
        workflow_key=TARGET,
        items=action["items"],
        created_by=stale_marker,
    )
    assert fresh["batch"]["status"] == "planning"
    fresh_spec = json.loads(str(job_db.get_run_batch(run_id)["target_spec_json"]))
    assert fresh_spec["planning_attempt"] == 3
    assert _acceptance_request_ids(job_db, run_id) == {first["id"], second["id"]}


def test_expansion_run_service_batch_recovers_action_after_receipt_crash(
    client, monkeypatch
) -> None:
    job_db, settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    service = RunService(job_db, settings, materials_service=client.app.state.materials_service)
    accepted = service.create_run(
        "agent-preflight-target",
        workflow_key="agent-preflight-target",
        items=[manifest_item(receipt, jobs)],
        created_by="ordinary-expansion-seed",
    )
    run_id = str(accepted["run"]["id"])
    before = _target_effects(job_db)
    request = _create(
        scoped,
        {"kind": "run_create", "items": [manifest_item(receipt, jobs)]},
        "acceptance-expansion-run-service",
    ).json()["request"]
    original_resolve = job_db.resolve_studio_agent_action_request
    _crash_receipt(job_db, monkeypatch, "ordinary expansion receipt crash")
    with pytest.raises(RuntimeError, match="ordinary expansion receipt crash"):
        _confirm(client, request)
    _restore_receipt(job_db, monkeypatch, original_resolve)
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["result"]["run_id"] == run_id
    assert _target_effects(job_db) == before
    assert _acceptance_request_ids(job_db, run_id) == {request["id"]}
    assert "ordinary-expansion-seed" in job_db.get_run_batch(run_id)["created_by"]


@pytest.mark.parametrize("terminal", ["failed", "cancelled"])
def test_async_terminal_reset_recovers_after_receipt_crash(
    client, monkeypatch, terminal: str
) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    _publish_plain(job_db, ["material"])
    first = _create(
        scoped,
        {"kind": "run_create", "mode": "async", "items": [manifest_item(receipt, jobs)]},
        f"acceptance-async-first-{terminal}",
    ).json()["request"]
    accepted = _confirm(client, first)
    assert accepted.status_code == 200, accepted.text
    run_id = accepted.json()["request"]["result"]["run_id"]
    if terminal == "failed":
        job_db.fail_run_batch(run_id, "seed terminal failure")
    else:
        job_db.transition_run_batch(
            run_id, from_statuses=("pending", "running"), to_status="cancelled"
        )
    assert job_db.get_run_batch(run_id)["status"] == terminal
    before = _target_effects(job_db)
    second = _create(
        scoped,
        {"kind": "run_create", "mode": "async", "items": [manifest_item(receipt, jobs)]},
        f"acceptance-async-reset-{terminal}",
    ).json()["request"]
    original_resolve = job_db.resolve_studio_agent_action_request
    _crash_receipt(job_db, monkeypatch, f"async {terminal} reset receipt crash")
    with pytest.raises(RuntimeError, match=f"async {terminal} reset receipt crash"):
        _confirm(client, second)
    assert job_db.get_run_batch(run_id)["status"] == "pending"
    assert job_db.get_studio_agent_action_request(second["id"])["status"] == "confirming"
    _restore_receipt(job_db, monkeypatch, original_resolve)
    _expire_lease(job_db, second["id"])

    recovered = _confirm(client, second)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["result"]["run_id"] == run_id
    assert recovered.json()["request"]["result"]["batch_status"] == "pending"
    assert _target_effects(job_db) == before
    assert _acceptance_request_ids(job_db, run_id) == {first["id"], second["id"]}


def test_async_reset_failure_does_not_record_acceptance(client, monkeypatch) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    _publish_plain(job_db, ["material"])
    first = _create(
        scoped,
        {"kind": "run_create", "mode": "async", "items": [manifest_item(receipt, jobs)]},
        "acceptance-reset-noop-first",
    ).json()["request"]
    accepted = _confirm(client, first)
    run_id = accepted.json()["request"]["result"]["run_id"]
    job_db.fail_run_batch(run_id, "reset remains failed")
    second = _create(
        scoped,
        {"kind": "run_create", "mode": "async", "items": [manifest_item(receipt, jobs)]},
        "acceptance-reset-noop-second",
    ).json()["request"]

    def fail_reset(*args, **kwargs):
        raise RuntimeError("reset did not happen")

    monkeypatch.setattr(job_db, "reset_run_batch_for_resubmit", fail_reset)
    with pytest.raises(RuntimeError, match="reset did not happen"):
        _confirm(client, second)

    assert job_db.get_run_batch(run_id)["status"] == "failed"
    assert job_db.get_studio_agent_action_request(second["id"])["status"] == "confirming"
    assert _acceptance_request_ids(job_db, run_id) == {first["id"]}


def test_resume_action_requires_atomic_awaiting_to_feeding_transition(client, monkeypatch) -> None:
    job_db, settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    create_request = _create(
        scoped,
        {"kind": "run_create", "items": [manifest_item(receipt, jobs)]},
        "atomic-resume-create",
    ).json()["request"]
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
    request = _create(
        scoped,
        {
            "kind": "run_expansion_resume",
            "run_id": run_id,
            "planning_content_hash": spec["planning_artifact"]["content_hash"],
            "items_total": int(batch["items_total"]),
        },
        "atomic-resume-gate",
    ).json()["request"]
    original_get_run = job_db.get_run
    calls = 0

    def pause_before_execute(run_id):
        nonlocal calls
        calls += 1
        if calls == 3:
            RunExpansionBatchQueries(job_db).transition_run_batch(
                run_id, from_statuses=("awaiting_confirmation",), to_status="paused"
            )
        return original_get_run(run_id)

    monkeypatch.setattr(job_db, "get_run", pause_before_execute)
    _expire_lease(job_db, request["id"])

    paused = _confirm(client, request)

    assert paused.status_code == 409, paused.text
    assert calls == 3
    assert job_db.get_run_batch(run_id)["status"] == "paused"
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    monkeypatch.setattr(job_db, "get_run", original_get_run)
    resumed = RunService(
        job_db, settings, materials_service=client.app.state.materials_service
    ).resume_run_batch("agent-preflight-target", run_id)
    assert resumed["batch"]["status"] == "awaiting_confirmation"
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["result"]["batch_status"] == "pending"
    assert job_db.get_run_batch(run_id)["status"] == "pending"


def test_feeding_jsonb_spec_semantics_accept_and_recover(client, monkeypatch) -> None:
    job_db, settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    create_action = {"kind": "run_create", "items": [manifest_item(receipt, jobs)]}
    first = _create(scoped, create_action, "jsonb-feeding-first").json()["request"]
    created = _confirm(client, first)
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
    spec = json.loads(str(batch["target_spec_json"]))
    resume = _create(
        scoped,
        {
            "kind": "run_expansion_resume",
            "run_id": run_id,
            "planning_content_hash": spec["planning_artifact"]["content_hash"],
            "items_total": int(batch["items_total"]),
        },
        "jsonb-feeding-resume",
    ).json()["request"]
    resumed = _confirm(client, resume)
    assert resumed.status_code == 200, resumed.text
    batch = job_db.get_run_batch(run_id)
    assert batch["status"] == "pending"
    assert json.loads(str(batch["target_spec_json"]))["phase"] == "feeding"
    canonical = json.dumps(spec | {"phase": "feeding"}, ensure_ascii=False, sort_keys=True)
    assert str(batch["target_spec_json"]) != canonical
    assert json.loads(str(batch["target_spec_json"])) == json.loads(canonical)
    before = _target_effects(job_db)
    original_batch_created_by = batch["created_by"]
    original_run_created_by = job_db.get_run(run_id)["created_by"]

    semantic_compare = studio_agent_async_reset._json_documents_equal
    monkeypatch.setattr(
        studio_agent_async_reset,
        "_json_documents_equal",
        lambda left, right: str(left) == str(right),
    )
    legacy = _create(scoped, create_action, "jsonb-feeding-legacy-text").json()["request"]
    rejected = _confirm(client, legacy)
    assert rejected.status_code == 409, rejected.text
    assert job_db.get_studio_agent_action_request(legacy["id"])["status"] == "confirming"
    assert _acceptance_request_ids(job_db, run_id) == {first["id"]}
    assert _target_effects(job_db) == before
    monkeypatch.setattr(studio_agent_async_reset, "_json_documents_equal", semantic_compare)

    second = _create(scoped, {**create_action, "mode": "sync"}, "jsonb-feeding-second").json()[
        "request"
    ]
    original_resolve = job_db.resolve_studio_agent_action_request
    _crash_receipt(job_db, monkeypatch, "jsonb feeding receipt crash")
    with pytest.raises(RuntimeError, match="jsonb feeding receipt crash"):
        _confirm(client, second)
    assert job_db.get_studio_agent_action_request(second["id"])["status"] == "confirming"
    assert _acceptance_request_ids(job_db, run_id) == {first["id"], second["id"]}
    assert _target_effects(job_db) == before
    _restore_receipt(job_db, monkeypatch, original_resolve)
    _expire_lease(job_db, second["id"])

    recovered = _confirm(client, second)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["status"] == "confirmed"
    assert recovered.json()["request"]["result"]["run_id"] == run_id
    assert _confirm(client, second).status_code == 200
    assert _acceptance_request_ids(job_db, run_id) == {first["id"], second["id"]}
    assert legacy["id"] not in _acceptance_request_ids(job_db, run_id)
    assert _target_effects(job_db) == before
    assert job_db.get_run_batch(run_id)["created_by"] == original_batch_created_by
    assert job_db.get_run(run_id)["created_by"] == original_run_created_by


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        ('{"b":[2,1],"a":true}', '{ "a": true, "b": [2, 1] }', True),
        ('{"a":1}', '{"a":2}', False),
        ('{"a":true}', '{"a":1}', False),
        ("1", "1.0", False),
        ('{"a":', '{"a":1}', False),
        ('{"a":1}', "not-json", False),
        ("NaN", "NaN", False),
        (None, "{}", False),
    ],
)
def test_async_spec_comparison_uses_strict_json_semantics(left, right, expected: bool) -> None:
    assert studio_agent_async_reset._json_documents_equal(left, right) is expected


@pytest.mark.parametrize("stored_spec", ["{}", "{"])
def test_async_different_or_malformed_spec_still_rejects(
    client, monkeypatch, stored_spec: str
) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    _publish_plain(job_db, ["material"])
    action = {"kind": "run_create", "mode": "async", "items": [manifest_item(receipt, jobs)]}
    first = _create(scoped, action, "different-spec-first").json()["request"]
    accepted = _confirm(client, first)
    assert accepted.status_code == 200, accepted.text
    run_id = accepted.json()["request"]["result"]["run_id"]
    before = _target_effects(job_db)
    original_created_by = job_db.get_run_batch(run_id)["created_by"]
    with job_db.write() as conn:
        conn.execute(
            "update run_batches set target_spec_json=%s where run_id=%s",
            (stored_spec, run_id),
        )
    second = _create(scoped, action, "different-spec-second").json()["request"]

    rejected = _confirm(client, second)

    assert rejected.status_code == 409, rejected.text
    assert job_db.get_studio_agent_action_request(second["id"])["status"] == "confirming"
    assert _acceptance_request_ids(job_db, run_id) == {first["id"]}
    assert _target_effects(job_db) == before
    assert job_db.get_run_batch(run_id)["created_by"] == original_created_by


@pytest.mark.parametrize("outcome", ["raise", "miss"])
def test_completed_depleted_reset_failure_never_confirms(client, monkeypatch, outcome: str) -> None:
    job_db, settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    _publish_plain(job_db, ["material"])
    first = _create(
        scoped,
        {"kind": "run_create", "mode": "async", "items": [manifest_item(receipt, jobs)]},
        f"depleted-first-{outcome}",
    ).json()["request"]
    accepted = _confirm(client, first)
    run_id = accepted.json()["request"]["result"]["run_id"]
    feeder = RunBatchFeeder(job_db, settings, materials_service=client.app.state.materials_service)
    assert feeder.consume_once() is True
    assert job_db.get_run_batch(run_id)["status"] == "completed"
    with job_db.write() as conn:
        conn.execute("delete from jobs where run_id=%s", (run_id,))
    assert job_db.count_jobs_in_run(run_id) == 0
    assert int(job_db.get_run_batch(run_id)["jobs_created"]) > 0
    before = _target_effects(job_db)
    second = _create(
        scoped,
        {"kind": "run_create", "mode": "async", "items": [manifest_item(receipt, jobs)]},
        f"depleted-second-{outcome}",
    ).json()["request"]
    original_reset = job_db.reset_run_batch_for_resubmit
    original_resolve = job_db.resolve_studio_agent_action_request

    if outcome == "raise":

        def fail_reset(*args, **kwargs):
            raise RuntimeError("depleted reset failed")

        monkeypatch.setattr(job_db, "reset_run_batch_for_resubmit", fail_reset)
        with pytest.raises(RuntimeError, match="depleted reset failed"):
            _confirm(client, second)
    else:
        monkeypatch.setattr(job_db, "reset_run_batch_for_resubmit", lambda *args: None)
        rejected = _confirm(client, second)
        assert rejected.status_code == 409, rejected.text
    _crash_receipt(job_db, monkeypatch, "depleted recovery crashed")
    _expire_lease(job_db, second["id"])

    recovered = _confirm(client, second)

    assert recovered.status_code == 409, recovered.text
    assert job_db.get_studio_agent_action_request(second["id"])["status"] == "confirming"
    assert job_db.get_run_batch(run_id)["status"] == "completed"
    assert _acceptance_request_ids(job_db, run_id) == {first["id"]}
    assert _target_effects(job_db) == before
    monkeypatch.setattr(job_db, "reset_run_batch_for_resubmit", original_reset)
    _restore_receipt(job_db, monkeypatch, original_resolve)


@pytest.mark.parametrize("terminal", ["failed", "cancelled"])
def test_competitor_reset_cas_miss_recovers_action(client, monkeypatch, terminal: str) -> None:
    job_db, _settings, _storage, receipt, jobs, scoped = _setup(client, monkeypatch)
    _publish_plain(job_db, ["material"])
    first = _create(
        scoped,
        {"kind": "run_create", "mode": "async", "items": [manifest_item(receipt, jobs)]},
        f"competitor-first-{terminal}",
    ).json()["request"]
    accepted = _confirm(client, first)
    run_id = accepted.json()["request"]["result"]["run_id"]
    if terminal == "failed":
        job_db.fail_run_batch(run_id, "competitor reset seed")
    else:
        job_db.transition_run_batch(
            run_id, from_statuses=("pending", "running"), to_status="cancelled"
        )
    before = _target_effects(job_db)
    second = _create(
        scoped,
        {"kind": "run_create", "mode": "async", "items": [manifest_item(receipt, jobs)]},
        f"competitor-second-{terminal}",
    ).json()["request"]
    original_reset = job_db.reset_run_batch_for_resubmit
    original_resolve = job_db.resolve_studio_agent_action_request

    def competitor_reset(run_id, target_spec, items_total, created_by=""):
        assert original_reset(run_id, target_spec, items_total) is not None
        return original_reset(run_id, target_spec, items_total, created_by)

    monkeypatch.setattr(job_db, "reset_run_batch_for_resubmit", competitor_reset)
    _crash_receipt(job_db, monkeypatch, "competitor reset receipt crash")
    with pytest.raises(RuntimeError, match="competitor reset receipt crash"):
        _confirm(client, second)
    assert job_db.get_run_batch(run_id)["status"] == "pending"
    assert job_db.get_studio_agent_action_request(second["id"])["status"] == "confirming"
    _restore_receipt(job_db, monkeypatch, original_resolve)
    monkeypatch.setattr(job_db, "reset_run_batch_for_resubmit", original_reset)
    _expire_lease(job_db, second["id"])

    recovered = _confirm(client, second)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["result"]["run_id"] == run_id
    assert recovered.json()["request"]["result"]["batch_status"] == "pending"
    assert _target_effects(job_db) == before
    assert _acceptance_request_ids(job_db, run_id) == {first["id"], second["id"]}
