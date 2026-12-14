"""Real scoped-request/full-session confirmation tests for DB authoring (#1636)."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from pydantic import ValidationError

from server.app.auth import scoped_tokens
from server.app.auth.passwords import hash_password
from server.app.routes.studio_agent_action_request_contracts import StudioAgentActionRequestCreate
from server.app.services.demo_node_seed import DEMO_NODE_SOURCES
from server.app.services.node_code_seeding import seed_workspace_node_code
from server.app.services.node_code_validation import code_hash
from server.app.services.node_codes import NodeCodeService
from server.app.services.studio_agent_action_requests import _payload_hash
from server.app.services.workflow_draft_cas import save_workflow_draft_if_unchanged
from server.app.services.workflow_revisions import WorkflowRevisionService
from server.app.workflows.revision_format import definition_to_yaml
from tests.helpers import load_builtin_definition

TARGET = "authoring-target"
CODE = "def run(ctx):\n    return {'approved': True}\n"
OTHER_CODE = "def run(ctx):\n    return {'other': True}\n"


def _workspace(job_db) -> None:
    job_db.create_workspace(TARGET, workspace_id=TARGET)
    definition = replace(load_builtin_definition("education_video_problems_generation"), key=TARGET)
    WorkflowRevisionService(job_db).ensure_active_revision(TARGET, definition)
    service = NodeCodeService(job_db)
    for node_key, relative in DEMO_NODE_SOURCES:
        seed_workspace_node_code(
            service,
            TARGET,
            TARGET,
            node_key,
            (Path(__file__).parents[2] / relative).read_text(encoding="utf-8"),
            "test seed",
        )


def _user(job_db, username: str) -> str:
    return str(job_db.create_user(username, password_hash=hash_password("pw1"))["id"])


def _scoped(client, job_db, user_id: str):
    token = scoped_tokens.mint_scoped_token(job_db, user_id)
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    return scoped


def _session(client, username: str):
    session = client.__class__(client.app)
    response = session.post("/api/auth/login", json={"username": username, "password": "pw1"})
    assert response.status_code == 200, response.text
    session.headers["x-agent-legion-request"] = "1"
    return session


def _create(scoped, action: dict, key: str = "authoring-1"):
    return scoped.post(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/action-requests",
        json={"action": action, "idempotency_key": key},
    )


def _confirm(client, request: dict, key: str = "human-1", **overrides):
    body = {
        "expected_payload_hash": request["payload_hash"],
        "expected_version": request["version"],
        "confirmation_key": key,
    }
    body.update(overrides)
    return client.post(f"/api/studio-agent/action-requests/{request['id']}/confirm", json=body)


def _workflow_yaml(label: str) -> str:
    definition = load_builtin_definition("education_video_problems_generation")
    return definition_to_yaml(replace(definition, key=TARGET, label=label))


def _workflow_action(label: str = "Approved draft", generation: int = 0) -> dict:
    return {
        "kind": "workflow_draft_save",
        "definition_yaml": _workflow_yaml(label),
        "expected_base_generation": generation,
    }


def _active_id(job_db) -> str:
    revision = job_db.get_active_workflow_revision(TARGET, TARGET)
    assert revision is not None
    return str(revision["id"])


def _generation(job_db) -> int:
    return int(job_db.get_workspace_workflow_draft_state(TARGET)["generation"])


def _expire_lease(job_db, request_id: str) -> None:
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request_id,),
        )


@pytest.mark.no_db
@pytest.mark.parametrize(
    "action",
    [
        _workflow_action(),
        {"kind": "node_code_draft_save", "node_key": "n", "code": CODE},
        {
            "kind": "node_prompt_save",
            "node_key": "n",
            "prompt": "p",
            "expected_base_generation": 0,
        },
        {
            "kind": "skill_version_save",
            "skill_key": "target/skill",
            "files": [{"path": "SKILL.md", "content": "x"}],
            "new_tag": "v2",
            "message": "m",
            "expected_head": "a" * 40,
        },
        {
            "kind": "shared_materials_save",
            "files": [{"path": "map.json", "content": "{}"}],
            "expected_snapshot_hash": "b" * 64,
            "expected_snapshot_generation": 0,
        },
    ],
)
def test_authoring_actions_are_strict_discriminated_contracts(action) -> None:
    payload = StudioAgentActionRequestCreate.model_validate(
        {"action": action, "idempotency_key": "strict"}
    )
    assert payload.action.kind == action["kind"]
    with pytest.raises(ValidationError):
        StudioAgentActionRequestCreate.model_validate(
            {"action": dict(action, unexpected=True), "idempotency_key": "strict"}
        )
    if "files" in action:
        with pytest.raises(ValidationError):
            StudioAgentActionRequestCreate.model_validate(
                {
                    "action": dict(
                        action,
                        files=[dict(action["files"][0], unexpected=True)],
                    ),
                    "idempotency_key": "strict",
                }
            )


def test_workflow_confirm_is_draft_only_and_replay_ignores_later_base(client, job_db) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    active = _active_id(job_db)
    created = _create(scoped, _workflow_action())
    assert created.status_code == 200, created.text
    request = created.json()["request"]
    assert request["status"] == "pending"
    assert request["requested_by"] == admin_id
    assert job_db.get_workspace_workflow_draft(TARGET) is None

    assert _confirm(scoped, request).status_code == 403
    assert _confirm(client, request, expected_payload_hash="0" * 64).status_code == 409
    assert _confirm(client, request, expected_version=2).status_code == 409
    assert job_db.get_workspace_workflow_draft(TARGET) is None

    confirmed = _confirm(client, request)
    assert confirmed.status_code == 200, confirmed.text
    receipt = confirmed.json()["request"]
    assert receipt["status"] == "confirmed"
    assert receipt["result"]["workflow_generation"] == 1
    assert receipt["result"]["workflow_definition_hash"]
    assert _generation(job_db) == 1
    assert _active_id(job_db) == active
    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from runs").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from jobs").fetchone()["n"] == 0

    save_workflow_draft_if_unchanged(job_db, TARGET, _workflow_yaml("Later human edit"), 1)
    replay = _confirm(client, request)
    assert replay.status_code == 200, replay.text
    assert replay.json()["request"]["result"] == receipt["result"]
    assert _confirm(client, request, key="wrong-key").status_code == 409
    assert _confirm(client, request, expected_payload_hash="f" * 64).status_code == 409
    assert _generation(job_db) == 2
    assert _create(scoped, _workflow_action()).json()["request"]["id"] == request["id"]
    assert (
        _create(
            scoped,
            _workflow_action("Different"),
        ).status_code
        == 409
    )


def test_authoring_owner_role_revocation_and_replay(client, job_db) -> None:
    _workspace(job_db)
    owner = _user(job_db, "authoring-owner")
    other = _user(job_db, "authoring-other-editor")
    outsider = _user(job_db, "authoring-outsider")
    job_db.upsert_workspace_member(TARGET, owner, "editor")
    job_db.upsert_workspace_member(TARGET, other, "editor")
    session = _session(client, "authoring-owner")
    other_session = _session(client, "authoring-other-editor")
    scoped = _scoped(client, job_db, owner)

    job_db.upsert_workspace_member(TARGET, _user(job_db, "authoring-viewer"), "viewer")
    viewer_token = scoped_tokens.mint_scoped_token(
        job_db, str(job_db.get_user_credentials("authoring-viewer")["id"])
    )
    viewer = client.__class__(client.app)
    viewer.headers["authorization"] = f"Bearer {viewer_token}"
    assert _create(viewer, _workflow_action(), "viewer").status_code == 403
    assert (
        _create(_scoped(client, job_db, outsider), _workflow_action(), "outsider").status_code
        == 404
    )

    request = _create(scoped, _workflow_action(), "owner").json()["request"]
    assert _confirm(other_session, request).status_code == 404
    job_db.upsert_workspace_member(TARGET, owner, "viewer")
    assert _confirm(session, request).status_code == 403
    job_db.delete_workspace_member(TARGET, owner)
    assert _confirm(session, request).status_code == 404
    assert job_db.get_workspace_workflow_draft(TARGET) is None

    job_db.upsert_workspace_member(TARGET, owner, "editor")
    assert _confirm(session, request).status_code == 200
    assert _confirm(other_session, request).status_code == 404
    job_db.upsert_workspace_member(TARGET, owner, "viewer")
    denied_replay = _confirm(session, request)
    assert denied_replay.status_code == 403
    assert _generation(job_db) == 1
    job_db.upsert_workspace_member(TARGET, owner, "editor")
    assert _confirm(session, request).status_code == 200
    assert _generation(job_db) == 1


def test_prompt_uses_frozen_generation_for_preflight_and_execute(client, job_db) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    active = _active_id(job_db)
    action = {
        "kind": "node_prompt_save",
        "node_key": "write_script",
        "prompt": "Approved prompt",
        "prompt_mode": "overwrite",
        "expected_base_generation": 0,
    }
    request = _create(scoped, action, "prompt-stale").json()["request"]
    save_workflow_draft_if_unchanged(job_db, TARGET, _workflow_yaml("Concurrent human"), 0)

    stale = _confirm(client, request)
    assert stale.status_code == 409, stale.text
    current = job_db.get_workspace_workflow_draft_state(TARGET)
    assert current["definition_yaml"] == _workflow_yaml("Concurrent human")
    assert int(current["generation"]) == 1
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "pending"

    replacement = dict(action, expected_base_generation=1)
    pending = _create(scoped, replacement, "prompt-current").json()["request"]
    confirmed = _confirm(client, pending)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["request"]["result"]["workflow_generation"] == 2
    saved = job_db.get_workspace_workflow_draft_state(TARGET)
    assert "Approved prompt" in saved["definition_yaml"]
    assert "Concurrent human" in saved["definition_yaml"]
    assert int(saved["generation"]) == 2
    assert _active_id(job_db) == active
    assert _confirm(client, pending).status_code == 200
    assert _generation(job_db) == 2


def test_node_code_draft_hash_cas_and_no_publish(client, job_db) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    before = scoped.get(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/nodes/intake_knowledge_points/code"
    ).json()
    assert before["draft_code_hash"] is None
    published = NodeCodeService(job_db).get_effective_code(
        TARGET, TARGET, "intake_knowledge_points"
    )
    assert published is not None
    action = {
        "kind": "node_code_draft_save",
        "node_key": "intake_knowledge_points",
        "code": CODE,
        "expected_draft_hash": None,
    }
    request = _create(scoped, action, "code-stale").json()["request"]
    external = NodeCodeService(job_db).save_draft(
        TARGET, TARGET, "intake_knowledge_points", OTHER_CODE, "user:external"
    )

    assert _confirm(client, request).status_code == 409
    current = NodeCodeService(job_db).list_versions(TARGET, TARGET, "intake_knowledge_points")
    assert next(row for row in current if row["status"] == "draft")["code"] == OTHER_CODE
    replacement = dict(action, expected_draft_hash=external["code_hash"])
    pending = _create(scoped, replacement, "code-current").json()["request"]
    confirmed = _confirm(client, pending)
    assert confirmed.status_code == 200, confirmed.text
    result = confirmed.json()["request"]["result"]
    assert result["node_code_hash"] == code_hash(CODE)
    assert result["node_code_previous_hash"] == external["code_hash"]
    versions = NodeCodeService(job_db).list_versions(TARGET, TARGET, "intake_knowledge_points")
    draft = next(row for row in versions if row["status"] == "draft")
    assert draft["code"] == CODE
    assert draft["created_by"].endswith(pending["id"])
    effective = NodeCodeService(job_db).get_effective_code(
        TARGET, TARGET, "intake_knowledge_points"
    )
    assert effective["code_hash"] == published["code_hash"]
    assert _confirm(client, pending).json()["request"]["result"] == result


def test_workflow_receipt_crash_recovers_without_second_save(client, job_db, monkeypatch) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    request = _create(_scoped(client, job_db, admin_id), _workflow_action(), "crash").json()[
        "request"
    ]
    app_db = client.app.state.job_db
    original = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("receipt crashed")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="receipt crashed"):
        _confirm(client, request)
    assert _generation(job_db) == 1
    assert app_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original)
    _expire_lease(job_db, request["id"])
    recovered = _confirm(client, request)
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["result"]["workflow_generation"] == 1
    assert _generation(job_db) == 1


def test_execute_cas_miss_returns_pending_without_touching_competing_draft(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    request = _create(
        _scoped(client, job_db, admin_id), _workflow_action("Losing write"), "execute-race"
    ).json()["request"]
    from server.app.services import studio_agent_authoring_requests as authoring

    original = authoring.save_workflow_draft_if_unchanged

    def interleave(job_db, target, definition_yaml, base_generation):
        original(job_db, target, _workflow_yaml("Winning writer"), base_generation)
        return original(job_db, target, definition_yaml, base_generation)

    monkeypatch.setattr(authoring, "save_workflow_draft_if_unchanged", interleave)
    rejected = _confirm(client, request)

    assert rejected.status_code == 409, rejected.text
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "pending"
    current = job_db.get_workspace_workflow_draft_state(TARGET)
    assert int(current["generation"]) == 1
    assert "Winning writer" in current["definition_yaml"]
    assert "Losing write" not in current["definition_yaml"]


def test_accepted_action_with_later_write_stays_confirming_without_rebase(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    request = _create(
        _scoped(client, job_db, admin_id), _workflow_action("Accepted write"), "ambiguous"
    ).json()["request"]
    from server.app.services import studio_agent_authoring_requests as authoring

    original = authoring.StudioAgentAuthoringRequests.execute

    def write_then_crash(self, row, action):
        original(self, row, action)
        save_workflow_draft_if_unchanged(job_db, TARGET, _workflow_yaml("Later writer"), 1)
        raise RuntimeError("outcome unknown")

    monkeypatch.setattr(authoring.StudioAgentAuthoringRequests, "execute", write_then_crash)
    with pytest.raises(RuntimeError, match="outcome unknown"):
        _confirm(client, request)
    assert _generation(job_db) == 2

    monkeypatch.setattr(authoring.StudioAgentAuthoringRequests, "execute", original)
    _expire_lease(job_db, request["id"])
    recovered = _confirm(client, request)
    assert recovered.status_code == 409
    current = job_db.get_studio_agent_action_request(request["id"])
    assert current["status"] == "confirming"
    assert _generation(job_db) == 2
    assert "Later writer" in job_db.get_workspace_workflow_draft_state(TARGET)["definition_yaml"]


def test_accepting_marker_crash_before_execute_can_resume_on_same_base(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    request = _create(
        _scoped(client, job_db, admin_id), _workflow_action("Resume"), "pre-effect-crash"
    ).json()["request"]
    from server.app.services import studio_agent_authoring_requests as authoring

    original = authoring.StudioAgentAuthoringRequests.execute

    def never_execute(*args, **kwargs):
        raise RuntimeError("before domain execute")

    monkeypatch.setattr(authoring.StudioAgentAuthoringRequests, "execute", never_execute)
    with pytest.raises(RuntimeError, match="before domain execute"):
        _confirm(client, request)
    assert job_db.get_workspace_workflow_draft(TARGET) is None
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"

    monkeypatch.setattr(authoring.StudioAgentAuthoringRequests, "execute", original)
    _expire_lease(job_db, request["id"])
    recovered = _confirm(client, request)
    assert recovered.status_code == 200, recovered.text
    assert _generation(job_db) == 1


def test_authoring_ttl_expiry_and_concurrent_confirm_have_no_extra_effect(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    expired_action = _workflow_action("TTL")
    expired, _created = job_db.create_studio_agent_action_request(
        target_workspace_id=TARGET,
        kind=expired_action["kind"],
        requested_by=admin_id,
        idempotency_key="ttl",
        payload_json=json.dumps(expired_action, sort_keys=True, separators=(",", ":")),
        payload_hash=_payload_hash(TARGET, expired_action),
        ttl_seconds=-1,
    )
    read = scoped.get(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/action-requests/{expired['id']}"
    )
    assert read.json()["request"]["status"] == "expired"
    assert _confirm(client, expired).status_code == 409
    assert job_db.get_workspace_workflow_draft(TARGET) is None

    request = _create(scoped, _workflow_action("Concurrent"), "concurrent").json()["request"]
    from server.app.services import studio_agent_authoring_requests as authoring

    original = authoring.save_workflow_draft_if_unchanged
    started = Event()
    finish = Event()

    def blocked(*args, **kwargs):
        started.set()
        assert finish.wait(timeout=10)
        return original(*args, **kwargs)

    monkeypatch.setattr(authoring, "save_workflow_draft_if_unchanged", blocked)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(_confirm, client, request)
        assert started.wait(timeout=10)
        second = pool.submit(_confirm, client, request)
        assert second.result(timeout=10).status_code == 409
        finish.set()
        assert first.result(timeout=10).status_code == 200
    assert _generation(job_db) == 1


@pytest.mark.parametrize("transition", ["publish", "overwrite-publish", "archive", "rollback"])
def test_code_receipt_crash_then_third_party_transitions_never_reexecute(
    client, job_db, monkeypatch, transition
) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    action = {
        "kind": "node_code_draft_save",
        "node_key": "intake_knowledge_points",
        "code": CODE,
        "expected_draft_hash": None,
    }
    request = _create(_scoped(client, job_db, admin_id), action, "code-publish-after-crash").json()[
        "request"
    ]
    app_db = client.app.state.job_db
    original = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("code receipt crashed")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="code receipt crashed"):
        _confirm(client, request)
    versions = NodeCodeService(job_db).list_versions(TARGET, TARGET, "intake_knowledge_points")
    action_draft = next(row for row in versions if row["status"] == "draft")
    assert action_draft["created_by"].endswith(request["id"])
    seed = NodeCodeService(job_db).get_effective_code(TARGET, TARGET, "intake_knowledge_points")
    assert seed is not None

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original)
    if transition == "archive":
        archived = client.delete(f"/api/workspaces/{TARGET}/nodes/intake_knowledge_points/code")
        assert archived.status_code == 200, archived.text
    else:
        publish_hash = action_draft["code_hash"]
        if transition == "overwrite-publish":
            external = NodeCodeService(job_db).save_draft(
                TARGET, TARGET, "intake_knowledge_points", OTHER_CODE, "user:external"
            )
            publish_hash = external["code_hash"]
        published = client.post(
            f"/api/workspaces/{TARGET}/nodes/intake_knowledge_points/code/publish",
            json={"expected_hash": publish_hash},
        )
        assert published.status_code == 200, published.text
        if transition == "rollback":
            rolled_back = client.post(
                f"/api/workspaces/{TARGET}/nodes/intake_knowledge_points/code/rollback",
                json={"version": seed["version"]},
            )
            assert rolled_back.status_code == 200, rolled_back.text
    before_recovery = [
        (row["version"], row["status"], row["code_hash"], row["created_by"])
        for row in NodeCodeService(job_db).list_versions(TARGET, TARGET, "intake_knowledge_points")
    ]
    _expire_lease(job_db, request["id"])

    recovered = _confirm(client, request)

    assert recovered.status_code in (200, 409), recovered.text
    current = job_db.get_studio_agent_action_request(request["id"])
    if recovered.status_code == 200:
        result = recovered.json()["request"]["result"]
        assert result["node_code_version"] == action_draft["version"]
        assert result["node_code_hash"] == action_draft["code_hash"]
        assert current["status"] == "confirmed"
    else:
        assert current["status"] == "confirming"
    assert [
        (row["version"], row["status"], row["code_hash"], row["created_by"])
        for row in NodeCodeService(job_db).list_versions(TARGET, TARGET, "intake_knowledge_points")
    ] == before_recovery


def _retired_workflow_action() -> dict:
    action = _workflow_action("Retired execution")
    action["definition_yaml"] = (
        "execution:\n  provider: legacy-provider\n" + action["definition_yaml"]
    )
    return action


def test_retired_workflow_payload_is_rejected_at_create_without_effects(client, job_db) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    active = _active_id(job_db)

    response = _create(_scoped(client, job_db, admin_id), _retired_workflow_action(), "retired")

    assert response.status_code == 422, response.text
    assert "top-level execution is retired" in response.text
    with job_db.read() as conn:
        assert (
            conn.execute("select count(*) as n from studio_agent_action_requests").fetchone()["n"]
            == 0
        )
    assert job_db.get_workspace_workflow_draft(TARGET) is None
    assert _active_id(job_db) == active


def test_retired_workflow_pending_retry_recovery_and_cancel_never_stick(client, job_db) -> None:
    _workspace(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    action = _retired_workflow_action()
    row, created = job_db.create_studio_agent_action_request(
        target_workspace_id=TARGET,
        kind=action["kind"],
        requested_by=admin_id,
        idempotency_key="retired-pending",
        payload_json=json.dumps(action, sort_keys=True, separators=(",", ":")),
        payload_hash=_payload_hash(TARGET, action),
        ttl_seconds=3600,
    )
    assert created
    request = scoped.get(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/action-requests/{row['id']}"
    ).json()["request"]

    first = _confirm(client, request)
    assert first.status_code == 422, first.text
    current = job_db.get_studio_agent_action_request(row["id"])
    assert current["status"] == "pending"
    assert current["last_error"] == "RetiredWorkflowExecutionError"
    assert job_db.get_workspace_workflow_draft(TARGET) is None

    retry = _confirm(client, current)
    assert retry.status_code == 422, retry.text
    current = job_db.get_studio_agent_action_request(row["id"])
    assert current["status"] == "pending"

    external_yaml = _workflow_yaml("External draft")
    save_workflow_draft_if_unchanged(job_db, TARGET, external_yaml, 0)

    # 模拟旧实现已写入 accepting、但领域写入从未发生的恢复行。
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests set status='confirming',"
            " confirmed_by=%s, confirmation_key='human-1', claim_token='',"
            " claim_expires_at=current_timestamp - interval '1 second',"
            " result_json='{\"accepting\":true}' where id=%s",
            (admin_id, row["id"]),
        )
    recovered = _confirm(client, current)
    assert recovered.status_code == 422, recovered.text
    current = job_db.get_studio_agent_action_request(row["id"])
    assert current["status"] == "pending"
    assert current["last_error"] == "RetiredWorkflowExecutionError"
    current_draft = job_db.get_workspace_workflow_draft_state(TARGET)
    assert current_draft["definition_yaml"] == external_yaml
    assert current_draft["generation"] == 1

    cancelled = client.post(
        f"/api/studio-agent/action-requests/{row['id']}/cancel",
        json={
            "expected_payload_hash": current["payload_hash"],
            "expected_version": current["version"],
        },
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["request"]["status"] == "cancelled"
    assert job_db.get_workspace_workflow_draft_state(TARGET)["definition_yaml"] == external_yaml
