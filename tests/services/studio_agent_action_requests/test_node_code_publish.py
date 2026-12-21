"""CAS, TTL and crash-recovery proofs for confirmed node-code publishing."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from server.app.auth import scoped_tokens
from server.app.services.node_codes import NodeCodeService
from server.app.services.studio_agent_action_requests import _payload_hash
from server.app.services.workflow_revisions import WorkflowRevisionService
from server.app.workflows.definition import workflow_definition_from_dict

TARGET = "node-publish-service"
NODE = "transform"
CAPABILITY = "transform_capability"
CODE = "def run(ctx):\n    return {'version': 1}\n"
DRAFT_CODE = "def run(ctx):\n    return {'version': 2}\n"
OTHER_CODE = "def run(ctx):\n    return {'version': 3}\n"


def _workspace(job_db) -> None:
    job_db.create_workspace(TARGET, workspace_id=TARGET)
    definition = workflow_definition_from_dict(
        {
            "key": TARGET,
            "label": TARGET,
            "nodes": {
                "start": {"type": "start"},
                NODE: {"type": "code", "capability": CAPABILITY},
            },
            "edges": [{"source": "start", "target": NODE}],
        }
    )
    service = NodeCodeService(job_db)
    service.save_draft(TARGET, TARGET, NODE, CODE, "user:seed")
    service.publish(TARGET, TARGET, NODE)
    WorkflowRevisionService(job_db).ensure_active_revision(TARGET, definition)


def _draft(job_db, code: str = DRAFT_CODE) -> dict:
    return NodeCodeService(job_db).save_draft(TARGET, TARGET, NODE, code, "user:agent")


def _action(draft: dict) -> dict:
    return {
        "kind": "node_code_publish",
        "node_key": NODE,
        "expected_draft_hash": draft["code_hash"],
        "expected_capability": CAPABILITY,
    }


def _scoped(client, job_db):
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    token = scoped_tokens.mint_scoped_token(job_db, admin_id)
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
            "confirmation_key": "service-confirm",
        },
    )


def _versions(job_db) -> list[tuple]:
    return [
        (row["version"], row["status"], row["code_hash"])
        for row in NodeCodeService(job_db).list_versions(TARGET, TARGET, NODE)
    ]


def _expire_lease(job_db, request_id: str) -> None:
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request_id,),
        )


def test_equal_content_draft_first_confirm_still_publishes_its_own_version(client, job_db) -> None:
    _workspace(job_db)
    draft = _draft(job_db, CODE)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "equal-content").json()["request"]

    confirmed = _confirm(client, request)

    assert confirmed.status_code == 200, confirmed.text
    result = confirmed.json()["request"]["result"]
    assert result["node_code_version"] == draft["version"] == 2
    assert result["node_code_hash"] == draft["code_hash"]
    effective = NodeCodeService(job_db).get_effective_code(TARGET, TARGET, NODE)
    assert effective["version"] == draft["version"]
    assert effective["created_by"] == "user:agent"


def test_pre_execute_recovery_with_equal_effective_hash_still_publishes_draft(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    draft = _draft(job_db, CODE)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "pre-effect-equal-content").json()["request"]
    from server.app.services.studio_agent_node_codes import StudioAgentNodeCodeTools

    original = StudioAgentNodeCodeTools.execute

    def crash_before_execute(*args, **kwargs):
        raise RuntimeError("before node publish execute")

    monkeypatch.setattr(StudioAgentNodeCodeTools, "execute", crash_before_execute)
    with pytest.raises(RuntimeError, match="before node publish execute"):
        _confirm(client, request)
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    assert NodeCodeService(job_db).get_effective_code(TARGET, TARGET, NODE)["version"] == 1

    monkeypatch.setattr(StudioAgentNodeCodeTools, "execute", original)
    _expire_lease(job_db, request["id"])
    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    result = recovered.json()["request"]["result"]
    assert result["node_code_version"] == draft["version"] == 2
    effective = NodeCodeService(job_db).get_effective_code(TARGET, TARGET, NODE)
    assert effective["version"] == draft["version"]
    assert not any(
        row["status"] == "draft"
        for row in NodeCodeService(job_db).list_versions(TARGET, TARGET, NODE)
    )


def test_execute_with_pool_size_one_uses_only_guard_connection(
    job_db, settings, monkeypatch
) -> None:
    from server.app.jobs import JobQueries
    from server.app.services.studio_agent_node_codes import StudioAgentNodeCodeTools

    _workspace(job_db)
    draft = _draft(job_db)
    monkeypatch.setenv("AGENT_LEGION_DB_POOL_MAX_SIZE", "1")
    dsn = f"{job_db.dsn_identity}&application_name=node_publish_execute_pool1"
    queries = JobQueries(dsn, settings.data_dir / "jobs")
    tools = StudioAgentNodeCodeTools(queries, settings)
    action = _action(draft)
    request, _created = job_db.create_studio_agent_action_request(
        target_workspace_id=TARGET,
        kind=action["kind"],
        requested_by="user-1",
        idempotency_key="pool-one-execute",
        payload_json=json.dumps(action, sort_keys=True, separators=(",", ":")),
        payload_hash=_payload_hash(TARGET, action),
        ttl_seconds=3600,
    )

    outcome, claimed = queries.claim_studio_agent_action_request(
        str(request["id"]),
        payload_hash=str(request["payload_hash"]),
        expected_version=1,
        confirmation_key="pool-confirm",
        confirmer_id="user-1",
        claim_token="pool-claim",
    )
    assert outcome == "claimed"
    metadata = tools._service().accepting_snapshot(claimed, action)
    marked = queries.mark_studio_agent_action_accepting(
        str(request["id"]), "pool-claim", metadata=metadata
    )

    result = tools.execute(marked, action)

    assert result["node_code_version"] == draft["version"]
    assert result["node_code_hash"] == draft["code_hash"]
    effective = NodeCodeService(queries).get_effective_code(TARGET, TARGET, NODE)
    assert effective["version"] == draft["version"]
    acceptance = queries.get_studio_agent_node_code_acceptance(str(request["id"]))
    assert acceptance["entity_id"] == effective["id"]
    assert json.loads(acceptance["result_json"]) == result


def test_execute_hash_cas_race_returns_pending_and_preserves_competing_draft(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "execute-race").json()["request"]
    original = NodeCodeService.publish

    def overwrite_before_publish(
        self, workspace_id, workflow_key, node_key, expected_hash=None, *args, **kwargs
    ):
        self.save_draft(workspace_id, workflow_key, node_key, OTHER_CODE, "user:competing")
        return original(self, workspace_id, workflow_key, node_key, expected_hash, *args, **kwargs)

    monkeypatch.setattr(NodeCodeService, "publish", overwrite_before_publish)

    rejected = _confirm(client, request)

    assert rejected.status_code == 409, rejected.text
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "pending"
    effective = NodeCodeService(job_db).get_effective_code(TARGET, TARGET, NODE)
    assert effective["code"] == CODE
    current_draft = next(
        row
        for row in NodeCodeService(job_db).list_versions(TARGET, TARGET, NODE)
        if row["status"] == "draft"
    )
    assert current_draft["code"] == OTHER_CODE
    monkeypatch.setattr(NodeCodeService, "publish", original)
    assert _draft(job_db, DRAFT_CODE)["code_hash"] == draft["code_hash"]


def _publish_revision_mutation(job_db, mutation: str) -> None:
    nodes = {"start": {"type": "start"}}
    edges = []
    if mutation == "removed":
        nodes["remaining"] = {"type": "agent", "execution": {"runtime": "velites"}}
        edges.append({"source": "start", "target": "remaining"})
    else:
        nodes[NODE] = {
            "type": "agent" if mutation == "agent" else "code",
            "capability": "changed" if mutation == "capability" else CAPABILITY,
        }
        if mutation == "agent":
            nodes[NODE]["execution"] = {"runtime": "velites"}
        edges.append({"source": "start", "target": NODE})
    definition = workflow_definition_from_dict(
        {"key": TARGET, "label": TARGET, "nodes": nodes, "edges": edges}
    )
    WorkflowRevisionService(job_db).publish_workspace_revision(TARGET, definition)


@pytest.mark.parametrize("mutation", ["capability", "agent", "removed"])
def test_execute_revision_race_is_rejected_without_changing_code_versions(
    client, job_db, monkeypatch, mutation: str
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), f"execute-revision-{mutation}").json()["request"]
    before = _versions(job_db)
    original = NodeCodeService.publish

    def revise_then_publish(
        self, workspace_id, workflow_key, node_key, expected_hash=None, *args, **kwargs
    ):
        _publish_revision_mutation(job_db, mutation)
        return original(self, workspace_id, workflow_key, node_key, expected_hash, *args, **kwargs)

    monkeypatch.setattr(NodeCodeService, "publish", revise_then_publish)

    rejected = _confirm(client, request)

    assert rejected.status_code == 409, rejected.text
    assert _versions(job_db) == before
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "pending"


def test_recovery_returns_original_after_replaced_effective_snapshot(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "recovery-snapshot-race").json()["request"]
    app_db = client.app.state.job_db
    original_resolve = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("node publish receipt crashed")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="node publish receipt crashed"):
        _confirm(client, request)
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original_resolve)
    original_get = NodeCodeService.get_code_by_version
    replaced = False
    after_replace = []

    def replace_before_entity_read(self, workspace_id, workflow_key, node_key, version):
        nonlocal replaced, after_replace
        if not replaced:
            later = _draft(job_db, OTHER_CODE)
            NodeCodeService.publish(self, workspace_id, workflow_key, node_key, later["code_hash"])
            replaced = True
            after_replace = _versions(job_db)
        return original_get(self, workspace_id, workflow_key, node_key, version)

    monkeypatch.setattr(NodeCodeService, "get_code_by_version", replace_before_entity_read)
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert replaced is True
    assert recovered.status_code == 200, recovered.text
    result = recovered.json()["request"]["result"]
    assert result["node_code_version"] == draft["version"]
    assert result["node_code_hash"] == draft["code_hash"]
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirmed"
    assert _versions(job_db) == after_replace
    assert after_replace


def test_expired_request_never_publishes(client, job_db) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    action = _action(draft)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    expired, _created = job_db.create_studio_agent_action_request(
        target_workspace_id=TARGET,
        kind=action["kind"],
        requested_by=admin_id,
        idempotency_key="expired",
        payload_json=json.dumps(action, sort_keys=True, separators=(",", ":")),
        payload_hash=_payload_hash(TARGET, action),
        ttl_seconds=-1,
    )
    before = _versions(job_db)

    assert _confirm(client, expired).status_code == 409
    assert _versions(job_db) == before
    assert job_db.get_studio_agent_action_request(expired["id"])["status"] == "expired"


def test_receipt_crash_recovers_original_result_without_second_publish(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "receipt-crash").json()["request"]
    app_db = client.app.state.job_db
    original = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("node publish receipt crashed")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="node publish receipt crashed"):
        _confirm(client, request)
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    _draft(job_db, DRAFT_CODE)
    published_versions = _versions(job_db)
    assert (
        NodeCodeService(job_db).get_effective_code(TARGET, TARGET, NODE)["code_hash"]
        == draft["code_hash"]
    )

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original)
    _expire_lease(job_db, request["id"])
    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    result = recovered.json()["request"]["result"]
    assert {key: result[key] for key in ("node_key", "node_code_version", "node_code_hash")} == {
        "node_key": NODE,
        "node_code_version": draft["version"],
        "node_code_hash": draft["code_hash"],
    }
    assert _versions(job_db) == published_versions
    assert (
        _confirm(client, request).json()["request"]["result"]
        == recovered.json()["request"]["result"]
    )
    assert _versions(job_db) == published_versions


def test_receipt_crash_recovers_original_after_later_publish(client, job_db, monkeypatch) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "ambiguous-recovery").json()["request"]
    app_db = client.app.state.job_db
    original = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("node publish receipt crashed")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="node publish receipt crashed"):
        _confirm(client, request)
    later = _draft(job_db, OTHER_CODE)
    NodeCodeService(job_db).publish(TARGET, TARGET, NODE, later["code_hash"])
    before_recovery = _versions(job_db)
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original)
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    result = recovered.json()["request"]["result"]
    assert result["node_code_version"] == draft["version"]
    assert result["node_code_hash"] == draft["code_hash"]
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirmed"
    assert _versions(job_db) == before_recovery
    assert (
        NodeCodeService(job_db).get_effective_code(TARGET, TARGET, NODE)["code_hash"]
        == later["code_hash"]
    )


@pytest.mark.parametrize("transition", ["publish", "archive"])
def test_receipt_crash_then_third_party_republish_recovers_request_version(
    client, job_db, monkeypatch, transition: str
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), f"recovery-republish-{transition}").json()["request"]
    app_db = client.app.state.job_db
    original = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("node publish receipt crashed")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="node publish receipt crashed"):
        _confirm(client, request)
    if transition == "publish":
        later = _draft(job_db, OTHER_CODE)
        NodeCodeService(job_db).publish(TARGET, TARGET, NODE, later["code_hash"])
    else:
        NodeCodeService(job_db).archive_all(TARGET, TARGET, NODE)
    third_party = _draft(job_db, DRAFT_CODE)
    NodeCodeService(job_db).publish(TARGET, TARGET, NODE, third_party["code_hash"])
    before_recovery = _versions(job_db)
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original)
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    result = recovered.json()["request"]["result"]
    assert result["node_code_version"] == draft["version"]
    assert result["node_code_version"] != third_party["version"]
    assert result["node_code_hash"] == draft["code_hash"]
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirmed"
    assert _versions(job_db) == before_recovery


def test_receipt_crash_recovers_original_version_after_original_is_archived(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "recovery-original-archived").json()["request"]
    app_db = client.app.state.job_db
    original = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("node publish receipt crashed")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="node publish receipt crashed"):
        _confirm(client, request)
    NodeCodeService(job_db).archive_all(TARGET, TARGET, NODE)
    before_recovery = _versions(job_db)
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original)
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    result = recovered.json()["request"]["result"]
    assert result["node_code_version"] == draft["version"]
    assert result["node_code_hash"] == draft["code_hash"]
    assert _versions(job_db) == before_recovery


def test_recovery_rejects_third_party_hash_without_acceptance(client, job_db, monkeypatch) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "third-party-no-acceptance").json()["request"]
    from server.app.services.studio_agent_node_codes import StudioAgentNodeCodeTools

    original_execute = StudioAgentNodeCodeTools.execute

    def crash_before_execute(*args, **kwargs):
        raise RuntimeError("before node publish execute")

    monkeypatch.setattr(StudioAgentNodeCodeTools, "execute", crash_before_execute)
    with pytest.raises(RuntimeError, match="before node publish execute"):
        _confirm(client, request)
    monkeypatch.setattr(StudioAgentNodeCodeTools, "execute", original_execute)
    NodeCodeService(job_db).publish(TARGET, TARGET, NODE, draft["code_hash"])
    before_recovery = _versions(job_db)
    assert job_db.get_studio_agent_node_code_acceptance(str(request["id"])) is None
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 409, recovered.text
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    assert _versions(job_db) == before_recovery


def test_acceptance_write_failure_rolls_back_publish(client, job_db, monkeypatch) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    before = _versions(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "acceptance-rollback").json()["request"]
    app_db = client.app.state.job_db
    original_record = app_db.record_studio_agent_node_code_acceptance_tx

    def fail_acceptance(*args, **kwargs):
        raise RuntimeError("acceptance insert failed")

    monkeypatch.setattr(app_db, "record_studio_agent_node_code_acceptance_tx", fail_acceptance)
    with pytest.raises(RuntimeError, match="acceptance insert failed"):
        _confirm(client, request)

    assert _versions(job_db) == before
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    assert job_db.get_studio_agent_node_code_acceptance(str(request["id"])) is None

    monkeypatch.setattr(app_db, "record_studio_agent_node_code_acceptance_tx", original_record)
    _expire_lease(job_db, request["id"])
    retried = _confirm(client, request)
    assert retried.status_code == 200, retried.text
    assert retried.json()["request"]["result"]["node_code_version"] == draft["version"]


def test_uncommitted_third_party_before_accepting_cannot_retry_after_commit(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    from server.app.services.studio_agent_node_codes import StudioAgentNodeCodeTools

    started = Event()
    release = Event()

    def pause_after_publish(conn, entity):
        started.set()
        assert release.wait(timeout=10)

    with ThreadPoolExecutor(max_workers=1) as pool:
        third_party_future = pool.submit(
            NodeCodeService(job_db).publish,
            TARGET,
            TARGET,
            NODE,
            draft["code_hash"],
            after_publish=pause_after_publish,
        )
        assert started.wait(timeout=10)
        request = _create(scoped, _action(draft), "snapshot-transaction-race").json()["request"]
        original_execute = StudioAgentNodeCodeTools.execute

        def crash_before_execute(*args, **kwargs):
            raise RuntimeError("before node publish execute")

        monkeypatch.setattr(StudioAgentNodeCodeTools, "execute", crash_before_execute)
        with pytest.raises(RuntimeError, match="before node publish execute"):
            _confirm(client, request)
        monkeypatch.setattr(StudioAgentNodeCodeTools, "execute", original_execute)
        release.set()
        third_party = third_party_future.result(timeout=10)
    assert third_party["published_at"] < request["created_at"]
    _draft(job_db, DRAFT_CODE)
    before_recovery = _versions(job_db)
    assert job_db.get_studio_agent_node_code_acceptance(str(request["id"])) is None
    marker_before_recovery = str(
        job_db.get_studio_agent_action_request(request["id"])["result_json"]
    )
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 409, recovered.text
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    assert (
        job_db.get_studio_agent_action_request(request["id"])["result_json"]
        == marker_before_recovery
    )
    assert _versions(job_db) == before_recovery


def test_missing_accepting_snapshot_stays_confirming(client, job_db, monkeypatch) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "missing-snapshot").json()["request"]
    from server.app.services.studio_agent_node_codes import StudioAgentNodeCodeTools

    original_execute = StudioAgentNodeCodeTools.execute

    def crash_before_execute(*args, **kwargs):
        raise RuntimeError("before node publish execute")

    monkeypatch.setattr(StudioAgentNodeCodeTools, "execute", crash_before_execute)
    with pytest.raises(RuntimeError, match="before node publish execute"):
        _confirm(client, request)
    monkeypatch.setattr(StudioAgentNodeCodeTools, "execute", original_execute)
    before_recovery = _versions(job_db)
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests set result_json=%s where id=%s",
            (json.dumps({"accepting": True}), request["id"]),
        )
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 409, recovered.text
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    assert _versions(job_db) == before_recovery


def test_changed_accepting_snapshot_stays_confirming(client, job_db, monkeypatch) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "changed-snapshot").json()["request"]
    from server.app.services.studio_agent_node_codes import StudioAgentNodeCodeTools

    original_execute = StudioAgentNodeCodeTools.execute

    def crash_before_execute(*args, **kwargs):
        raise RuntimeError("before node publish execute")

    monkeypatch.setattr(StudioAgentNodeCodeTools, "execute", crash_before_execute)
    with pytest.raises(RuntimeError, match="before node publish execute"):
        _confirm(client, request)
    monkeypatch.setattr(StudioAgentNodeCodeTools, "execute", original_execute)
    NodeCodeService(job_db).archive_all(TARGET, TARGET, NODE)
    _draft(job_db, DRAFT_CODE)
    before_recovery = _versions(job_db)
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 409, recovered.text
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    assert _versions(job_db) == before_recovery


def test_receipt_crash_without_acceptance_record_stays_confirming(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "missing-acceptance").json()["request"]
    app_db = client.app.state.job_db
    original_resolve = app_db.resolve_studio_agent_action_request
    monkeypatch.setattr(app_db, "record_studio_agent_node_code_acceptance_tx", lambda *args: None)

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("node publish receipt crashed")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="node publish receipt crashed"):
        _confirm(client, request)
    assert job_db.get_studio_agent_node_code_acceptance(str(request["id"])) is None
    before_recovery = _versions(job_db)
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original_resolve)
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 409, recovered.text
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    assert _versions(job_db) == before_recovery


@pytest.mark.parametrize("mutation", ["entity_id", "version"])
def test_tampered_acceptance_identity_stays_confirming(
    client, job_db, monkeypatch, mutation: str
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), f"acceptance-tamper-{mutation}").json()["request"]
    app_db = client.app.state.job_db
    original_resolve = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("node publish receipt crashed")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="node publish receipt crashed"):
        _confirm(client, request)
    acceptance = job_db.get_studio_agent_node_code_acceptance(str(request["id"]))
    assert acceptance is not None
    with job_db.write() as conn:
        if mutation == "entity_id":
            other = _draft(job_db, OTHER_CODE)
            conn.execute(
                "update studio_agent_action_node_code_acceptances set entity_id=%s where request_id=%s",
                (other["id"], request["id"]),
            )
        else:
            result = json.loads(str(acceptance["result_json"]))
            result["node_code_version"] = 999
            conn.execute(
                "update studio_agent_action_node_code_acceptances set result_json=%s where request_id=%s",
                (json.dumps(result), request["id"]),
            )
    before_recovery = _versions(job_db)
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original_resolve)
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 409, recovered.text
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    assert _versions(job_db) == before_recovery


@pytest.mark.parametrize("transition", ["publish", "archive"])
def test_receipt_crash_then_later_transition_and_same_content_draft_recovers_original(
    client, job_db, monkeypatch, transition: str
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), f"recovery-later-{transition}").json()["request"]
    app_db = client.app.state.job_db
    original = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("node publish receipt crashed")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="node publish receipt crashed"):
        _confirm(client, request)
    if transition == "publish":
        later = _draft(job_db, OTHER_CODE)
        NodeCodeService(job_db).publish(TARGET, TARGET, NODE, later["code_hash"])
    else:
        NodeCodeService(job_db).archive_all(TARGET, TARGET, NODE)
    _draft(job_db, DRAFT_CODE)
    before_recovery = _versions(job_db)
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original)
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    result = recovered.json()["request"]["result"]
    assert result["node_code_version"] == draft["version"]
    assert result["node_code_hash"] == draft["code_hash"]
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirmed"
    assert _versions(job_db) == before_recovery
