"""Linearized snapshot, marker and size-limit checks for node-code publication."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import pytest

from server.app.auth import scoped_tokens
from server.app.services.job_errors import InvalidOperationError
from server.app.services.node_codes import NodeCodeService
from server.app.services.workflow_revisions import WorkflowRevisionService
from server.app.workflows.definition import workflow_definition_from_dict

TARGET = "node-publish-service"
NODE = "transform"
CAPABILITY = "transform_capability"
CODE = "def run(ctx):\n    return {'version': 1}\n"
DRAFT_CODE = "def run(ctx):\n    return {'version': 2}\n"
OTHER_CODE = "def run(ctx):\n    return {'version': 3}\n"
INVALID_MARKERS = [
    pytest.param("", id="empty-text"),
    pytest.param(" \t\n", id="whitespace"),
    pytest.param("{", id="malformed"),
    pytest.param("null", id="null"),
    pytest.param("false", id="false"),
    pytest.param("true", id="true"),
    pytest.param("0", id="zero"),
    pytest.param('""', id="json-empty-string"),
    pytest.param('"text"', id="json-string"),
    pytest.param("[]", id="array"),
    pytest.param('{"unexpected":true}', id="unexpected-object"),
    pytest.param('{"accepting":false}', id="accepting-false"),
    pytest.param('{"accepting":1}', id="accepting-one"),
    pytest.param('{"accepting":"true"}', id="accepting-string"),
    pytest.param('{"accepting":true}', id="missing-snapshot"),
]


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


def _cancel(client, request: dict):
    return client.post(
        f"/api/studio-agent/action-requests/{request['id']}/cancel",
        json={
            "expected_payload_hash": request["payload_hash"],
            "expected_version": request["version"],
        },
    )


def _set_code_limit(client, monkeypatch, value: int) -> None:
    workflows = client.app.state.settings.executor_runtime.workflows
    monkeypatch.setattr(workflows, "node_code_max_bytes", value)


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


@contextmanager
def _paused_third_party_publish(job_db, draft):
    started = Event()
    release = Event()

    def pause(conn, entity):
        started.set()
        assert release.wait(timeout=10)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            NodeCodeService(job_db).publish,
            TARGET,
            TARGET,
            NODE,
            draft["code_hash"],
            after_publish=pause,
        )
        yield started, release, future


def _crash_before_execute(monkeypatch):
    from server.app.services.studio_agent_node_codes import StudioAgentNodeCodeTools

    original = StudioAgentNodeCodeTools.execute

    def crash(*args, **kwargs):
        raise RuntimeError("before node publish execute")

    monkeypatch.setattr(StudioAgentNodeCodeTools, "execute", crash)
    return original


def _restore_execute(monkeypatch, original) -> None:
    from server.app.services.studio_agent_node_codes import StudioAgentNodeCodeTools

    monkeypatch.setattr(StudioAgentNodeCodeTools, "execute", original)


def _claim_before_first_mark(job_db, request):
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    outcome, claimed = job_db.claim_studio_agent_action_request(
        str(request["id"]),
        payload_hash=str(request["payload_hash"]),
        expected_version=1,
        confirmation_key="service-confirm",
        confirmer_id=admin_id,
        claim_token="claim-before-first-mark",
    )
    assert outcome == "claimed"
    assert claimed["result_json"] == "{}"
    return claimed


def _set_marker(job_db, request, marker: str) -> None:
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests set result_json=%s where id=%s",
            (marker, request["id"]),
        )


def test_create_rejects_draft_over_lowered_limit_without_publish(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    draft = _draft(job_db, DRAFT_CODE + "#" * 2048)
    before = _versions(job_db)
    scoped = _scoped(client, job_db)
    _set_code_limit(client, monkeypatch, 1024)

    rejected = _create(scoped, _action(draft), "lowered-create")

    assert rejected.status_code == 400, rejected.text
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    assert (
        job_db.get_studio_agent_action_request_by_key(
            admin_id, TARGET, "node_code_publish", "lowered-create"
        )
        is None
    )
    assert _versions(job_db) == before


@pytest.mark.parametrize("stage", ["pending", "accepting", "publish", "recovery-publish"])
def test_lowered_limit_returns_pending_and_cancel_then_new_request(
    client, job_db, monkeypatch, stage
) -> None:
    from server.app.services.studio_agent_node_codes import StudioAgentNodeCodeTools

    _workspace(job_db)
    draft = _draft(job_db, DRAFT_CODE + "#" * 2048)
    before = _versions(job_db)
    _set_code_limit(client, monkeypatch, 4096)
    scoped = _scoped(client, job_db)
    created = _create(scoped, _action(draft), f"lowered-{stage}")
    assert created.status_code == 200, created.text
    request = created.json()["request"]
    app_db = client.app.state.job_db
    original_mark = None
    mark_calls = []
    if stage in {"accepting", "recovery-publish"}:
        original_execute = _crash_before_execute(monkeypatch)
        with pytest.raises(RuntimeError, match="before node publish execute"):
            _confirm(client, request)
        _restore_execute(monkeypatch, original_execute)
        marker = str(job_db.get_studio_agent_action_request(request["id"])["result_json"])
        assert json.loads(marker)["accepting"] is True
        original_mark = app_db.mark_studio_agent_action_accepting

        def count_mark(*args, **kwargs):
            mark_calls.append(1)
            return original_mark(*args, **kwargs)

        monkeypatch.setattr(app_db, "mark_studio_agent_action_accepting", count_mark)
    original_validate = None
    if stage in {"pending", "accepting"}:
        _set_code_limit(client, monkeypatch, 1024)
    else:
        original_validate = StudioAgentNodeCodeTools.validate_request

        def lower_after_preflight(self, target, action, revision=None, draft=True):
            original_validate(self, target, action, revision, draft)
            if draft:
                _set_code_limit(client, monkeypatch, 1024)

        monkeypatch.setattr(StudioAgentNodeCodeTools, "validate_request", lower_after_preflight)
    if stage in {"accepting", "recovery-publish"}:
        _expire_lease(job_db, request["id"])

    rejected = _confirm(client, request)

    assert rejected.status_code == 400, rejected.text
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "pending"
    assert current["result_json"] == "{}"
    assert _versions(job_db) == before
    assert job_db.get_studio_agent_node_code_acceptance(str(request["id"])) is None
    if original_mark is not None:
        assert mark_calls == []
        monkeypatch.setattr(app_db, "mark_studio_agent_action_accepting", original_mark)
    if original_validate is not None:
        monkeypatch.setattr(StudioAgentNodeCodeTools, "validate_request", original_validate)
    cancelled = _cancel(client, current)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["request"]["status"] == "cancelled"

    _set_code_limit(client, monkeypatch, 4096)
    smaller = _draft(job_db)
    created = _create(scoped, _action(smaller), f"lowered-{stage}-small")
    assert created.status_code == 200, created.text
    confirmed = _confirm(client, created.json()["request"])
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["request"]["result"]["node_code_version"] == smaller["version"]
    new_request = created.json()["request"]
    assert job_db.get_studio_agent_node_code_acceptance(str(new_request["id"])) is not None


def test_generic_invalid_operation_after_accepting_stays_confirming(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    before = _versions(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "generic-invalid-operation").json()["request"]

    def reject_publish(*args, **kwargs):
        raise InvalidOperationError("unclassified publish validation")

    monkeypatch.setattr(NodeCodeService, "publish", reject_publish)

    rejected = _confirm(client, request)

    assert rejected.status_code == 400, rejected.text
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "confirming"
    assert json.loads(str(current["result_json"]))["accepting"] is True
    assert _versions(job_db) == before
    assert _cancel(client, current).status_code == 409


def test_claim_crash_before_first_mark_initializes_and_publishes_once(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "claim-before-first-mark").json()["request"]
    _claim_before_first_mark(job_db, request)
    original_publish = NodeCodeService.publish
    calls = []

    def count_publish(
        self, workspace_id, workflow_key, node_key, expected_hash=None, *args, **kwargs
    ):
        calls.append(node_key)
        return original_publish(
            self, workspace_id, workflow_key, node_key, expected_hash, *args, **kwargs
        )

    monkeypatch.setattr(NodeCodeService, "publish", count_publish)
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["status"] == "confirmed"
    assert calls == [NODE]
    assert recovered.json()["request"]["result"]["node_code_version"] == draft["version"]


@pytest.mark.parametrize("marker", INVALID_MARKERS)
def test_nonempty_or_invalid_marker_stays_confirming_without_publish(
    client, job_db, settings, monkeypatch, marker
) -> None:
    from server.app.services.studio_agent_node_codes import StudioAgentNodeCodeTools

    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    key = f"invalid-marker-{marker.encode().hex()}"
    request = _create(scoped, _action(draft), key).json()["request"]
    _claim_before_first_mark(job_db, request)
    _set_marker(job_db, request, marker)
    before = _versions(job_db)
    original_publish = NodeCodeService.publish
    calls = []

    def count_publish(*args, **kwargs):
        calls.append(1)
        return original_publish(*args, **kwargs)

    monkeypatch.setattr(NodeCodeService, "publish", count_publish)
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 409, recovered.text
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "confirming"
    assert current["result_json"] == marker
    assert _versions(job_db) == before
    assert calls == []
    assert not StudioAgentNodeCodeTools(job_db, settings)._service().needs_initialization(current)


@pytest.mark.parametrize("marker", [pytest.param("{}", id="empty-object"), *INVALID_MARKERS])
def test_abnormal_marker_with_existing_acceptance_recovers_without_second_publish(
    client, job_db, monkeypatch, marker
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "empty-marker-with-acceptance").json()["request"]
    app_db = client.app.state.job_db
    original_resolve = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("node publish receipt crashed")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="node publish receipt crashed"):
        _confirm(client, request)
    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original_resolve)
    acceptance = job_db.get_studio_agent_node_code_acceptance(str(request["id"]))
    assert acceptance is not None
    _draft(job_db, DRAFT_CODE)
    _set_marker(job_db, request, marker)
    before = _versions(job_db)

    def unexpected_publish(*args, **kwargs):
        pytest.fail("existing acceptance must be recovered before empty-marker initialization")

    monkeypatch.setattr(NodeCodeService, "publish", unexpected_publish)
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["result"]["node_code_version"] == draft["version"]
    assert _versions(job_db) == before
    assert job_db.get_studio_agent_node_code_acceptance(str(request["id"])) == acceptance


def test_third_party_before_snapshot_initialization_allows_first_publish(client, job_db) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "third-party-before-init").json()["request"]
    _claim_before_first_mark(job_db, request)
    NodeCodeService(job_db).publish(TARGET, TARGET, NODE, draft["code_hash"])
    _draft(job_db, DRAFT_CODE)
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["result"]["node_code_version"] == 3
    assert job_db.get_studio_agent_node_code_acceptance(str(request["id"])) is not None


def test_third_party_after_snapshot_initialization_conflicts_without_rewriting_marker(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    with _paused_third_party_publish(job_db, draft) as (started, release, third_party):
        assert started.wait(timeout=10)
        request = _create(scoped, _action(draft), "third-party-after-init").json()["request"]
        _claim_before_first_mark(job_db, request)
        original_publish = NodeCodeService.publish
        original_marker = {}
        after_commit = []

        def release_third_party(
            self, workspace_id, workflow_key, node_key, expected_hash=None, *args, **kwargs
        ):
            original_marker.update(job_db.get_studio_agent_action_request(request["id"]))
            if not release.is_set():
                release.set()
                third_party.result(timeout=10)
                _draft(job_db, DRAFT_CODE)
                after_commit.extend(_versions(job_db))
            return original_publish(
                self,
                workspace_id,
                workflow_key,
                node_key,
                expected_hash,
                *args,
                **kwargs,
            )

        monkeypatch.setattr(NodeCodeService, "publish", release_third_party)
        _expire_lease(job_db, request["id"])

        recovered = _confirm(client, request)

    assert original_marker, recovered.text
    assert recovered.status_code == 409, recovered.text
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    assert (
        job_db.get_studio_agent_action_request(request["id"])["result_json"]
        == original_marker["result_json"]
    )
    assert original_marker["result_json"] != "{}"
    assert _versions(job_db) == after_commit


def test_commit_after_recover_check_before_lock_keeps_original_marker(
    client, job_db, monkeypatch
) -> None:
    from server.app.services.node_code_action_publish import StudioAgentNodeCodePublishActions

    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    with _paused_third_party_publish(job_db, draft) as (started, release, third_party):
        assert started.wait(timeout=10)
        request = _create(scoped, _action(draft), "after-check-before-lock").json()["request"]
        original_execute = _crash_before_execute(monkeypatch)
        with pytest.raises(RuntimeError, match="before node publish execute"):
            _confirm(client, request)
        _restore_execute(monkeypatch, original_execute)
        original_recover = StudioAgentNodeCodePublishActions.recover_action

        def commit_after_check(self, row, action):
            result = original_recover(self, row, action)
            release.set()
            third_party.result(timeout=10)
            _draft(job_db, DRAFT_CODE)
            return result

        monkeypatch.setattr(
            StudioAgentNodeCodePublishActions,
            "recover_action",
            commit_after_check,
        )
        marker_before = str(job_db.get_studio_agent_action_request(request["id"])["result_json"])
        after_commit = []

        def commit_after_check(self, row, action):
            result = original_recover(self, row, action)
            release.set()
            third_party.result(timeout=10)
            _draft(job_db, DRAFT_CODE)
            after_commit.extend(_versions(job_db))
            return result

        monkeypatch.setattr(
            StudioAgentNodeCodePublishActions,
            "recover_action",
            commit_after_check,
        )
        marker_before = str(job_db.get_studio_agent_action_request(request["id"])["result_json"])
        _expire_lease(job_db, request["id"])

        recovered = _confirm(client, request)

    assert recovered.status_code == 409, recovered.text
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    assert job_db.get_studio_agent_action_request(request["id"])["result_json"] == marker_before
    assert _versions(job_db) == after_commit


def test_commit_while_own_lock_is_waiting_keeps_original_marker(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    with _paused_third_party_publish(job_db, draft) as (started, release, third_party):
        assert started.wait(timeout=10)
        request = _create(scoped, _action(draft), "after-own-lock").json()["request"]
        original_execute = _crash_before_execute(monkeypatch)
        with pytest.raises(RuntimeError, match="before node publish execute"):
            _confirm(client, request)
        _restore_execute(monkeypatch, original_execute)
        own_started = Event()
        original_publish = NodeCodeService.publish

        def signal_own_lock_attempt(
            self, workspace_id, workflow_key, node_key, expected_hash=None, *args, **kwargs
        ):
            own_started.set()
            release.set()
            third_party.result(timeout=10)
            _draft(job_db, DRAFT_CODE)
            after_commit.extend(_versions(job_db))
            return original_publish(
                self,
                workspace_id,
                workflow_key,
                node_key,
                expected_hash,
                *args,
                **kwargs,
            )

        monkeypatch.setattr(NodeCodeService, "publish", signal_own_lock_attempt)
        after_commit = []
        marker_before = str(job_db.get_studio_agent_action_request(request["id"])["result_json"])
        _expire_lease(job_db, request["id"])
        with ThreadPoolExecutor(max_workers=1) as pool:
            recovered_future = pool.submit(_confirm, client, request)
            assert own_started.wait(timeout=10)
            recovered = recovered_future.result(timeout=10)

    assert recovered.status_code == 409, recovered.text
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    assert job_db.get_studio_agent_action_request(request["id"])["result_json"] == marker_before
    assert _versions(job_db) == after_commit


def test_first_snapshot_conflict_rolls_back_pending_and_retries(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    with _paused_third_party_publish(job_db, draft) as (started, release, third_party):
        assert started.wait(timeout=10)
        request = _create(scoped, _action(draft), "first-conflict-retry").json()["request"]
        original_publish = NodeCodeService.publish

        def commit_before_own_publish(
            self, workspace_id, workflow_key, node_key, expected_hash=None, *args, **kwargs
        ):
            release.set()
            third_party.result(timeout=10)
            _draft(job_db, DRAFT_CODE)
            return original_publish(
                self,
                workspace_id,
                workflow_key,
                node_key,
                expected_hash,
                *args,
                **kwargs,
            )

        monkeypatch.setattr(NodeCodeService, "publish", commit_before_own_publish)
        rejected = _confirm(client, request)

    assert rejected.status_code == 409, rejected.text
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "pending"
    assert current["result_json"] == "{}"
    _draft(job_db, DRAFT_CODE)
    monkeypatch.setattr(NodeCodeService, "publish", original_publish)
    current = job_db.get_studio_agent_action_request(request["id"])

    retried = _confirm(client, dict(request, version=current["version"]))

    assert retried.status_code == 200, retried.text
    assert retried.json()["request"]["status"] == "confirmed"
    assert retried.json()["request"]["result"]["node_code_version"] == 3
