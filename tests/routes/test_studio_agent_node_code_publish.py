"""Node-code publish requests: pending-only scoped writes and human confirmation."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.app.auth import scoped_tokens
from server.app.auth.passwords import hash_password
from server.app.routes.studio_agent_action_request_contracts import StudioAgentActionRequestCreate
from server.app.services.node_codes import NodeCodeService
from server.app.services.workflow_revisions import WorkflowRevisionService
from server.app.workflows.definition import workflow_definition_from_dict

TARGET = "node-publish-target"
NODE = "transform"
CAPABILITY = "transform_capability"
CODE = "def run(ctx):\n    return {'version': 1}\n"
DRAFT_CODE = "def run(ctx):\n    return {'version': 2}\n"
OTHER_CODE = "def run(ctx):\n    return {'version': 3}\n"


def _definition(capability: str = CAPABILITY, node_type: str = "code", include_node: bool = True):
    nodes = {"start": {"type": "start"}}
    edges = []
    if include_node:
        nodes[NODE] = {"type": node_type, "capability": capability}
        if node_type == "agent":
            nodes[NODE]["execution"] = {"runtime": "velites"}
        edges.append({"source": "start", "target": NODE})
    else:
        nodes["remaining"] = {"type": "agent", "execution": {"runtime": "velites"}}
        edges.append({"source": "start", "target": "remaining"})
    return workflow_definition_from_dict(
        {"key": TARGET, "label": TARGET, "nodes": nodes, "edges": edges}
    )


def _workspace(job_db) -> None:
    job_db.create_workspace(TARGET, workspace_id=TARGET)
    service = NodeCodeService(job_db)
    service.save_draft(TARGET, TARGET, NODE, CODE, "user:seed")
    service.publish(TARGET, TARGET, NODE)
    WorkflowRevisionService(job_db).ensure_active_revision(TARGET, _definition())


def _draft(job_db, code: str = DRAFT_CODE) -> dict:
    return NodeCodeService(job_db).save_draft(TARGET, TARGET, NODE, code, "user:agent")


def _action(draft: dict, capability: str = CAPABILITY) -> dict:
    return {
        "kind": "node_code_publish",
        "node_key": NODE,
        "expected_draft_hash": draft["code_hash"],
        "expected_capability": capability,
    }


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


def _create(scoped, action: dict, key: str = "node-publish-1"):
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


def _cancel(client, request: dict):
    return client.post(
        f"/api/studio-agent/action-requests/{request['id']}/cancel",
        json={
            "expected_payload_hash": request["payload_hash"],
            "expected_version": request["version"],
        },
    )


def _versions(job_db) -> list[tuple]:
    return [
        (row["version"], row["status"], row["code_hash"])
        for row in NodeCodeService(job_db).list_versions(TARGET, TARGET, NODE)
    ]


@pytest.mark.no_db
def test_node_code_publish_action_is_strict_and_allows_empty_capability() -> None:
    action = {
        "kind": "node_code_publish",
        "node_key": NODE,
        "expected_draft_hash": "a" * 64,
        "expected_capability": "",
    }
    payload = StudioAgentActionRequestCreate.model_validate(
        {"action": action, "idempotency_key": "strict"}
    )
    assert payload.action.expected_capability == ""
    for invalid in (
        dict(action, unexpected=True),
        dict(action, expected_draft_hash="not-a-hash"),
        dict(action, expected_capability=None),
        {key: value for key, value in action.items() if key != "expected_capability"},
    ):
        with pytest.raises(ValidationError):
            StudioAgentActionRequestCreate.model_validate(
                {"action": invalid, "idempotency_key": "strict"}
            )


def test_pending_confirm_replay_and_effective_hash_read(client, job_db) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    before = _versions(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    action = _action(draft)

    created = _create(scoped, action)

    assert created.status_code == 200, created.text
    request = created.json()["request"]
    assert request["status"] == "pending"
    assert request["action"] == action
    assert request["requested_by"] == admin_id
    assert request["result"] is None
    assert _versions(job_db) == before
    assert _confirm(scoped, request).status_code == 403
    assert _confirm(client, request, expected_payload_hash="0" * 64).status_code == 409
    assert _confirm(client, request, expected_version=2).status_code == 409
    assert _versions(job_db) == before

    confirmed = _confirm(client, request)

    assert confirmed.status_code == 200, confirmed.text
    receipt = confirmed.json()["request"]
    assert receipt["status"] == "confirmed"
    assert receipt["confirmed_by"] == admin_id
    assert {
        key: receipt["result"][key] for key in ("node_key", "node_code_version", "node_code_hash")
    } == {
        "node_key": NODE,
        "node_code_version": draft["version"],
        "node_code_hash": draft["code_hash"],
    }
    for path in (
        f"/api/workspaces/{TARGET}/nodes/{NODE}/code",
        f"/api/studio-agent/tools/workspaces/{TARGET}/nodes/{NODE}/code",
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/nodes/{NODE}/code",
    ):
        reader = client if path.startswith("/api/workspaces/") else scoped
        state = reader.get(path)
        assert state.status_code == 200, state.text
        assert state.json()["origin"] == "custom"
        assert state.json()["version"] == draft["version"]
        assert state.json()["code_hash"] == draft["code_hash"]
        assert state.json()["code"] == DRAFT_CODE
    published_versions = _versions(job_db)
    replay = _confirm(client, request)
    assert replay.status_code == 200, replay.text
    assert replay.json()["request"]["result"] == receipt["result"]
    assert _confirm(client, request, key="different-key").status_code == 409
    assert _versions(job_db) == published_versions
    assert _create(scoped, action).json()["request"]["id"] == request["id"]
    assert _create(scoped, dict(action, expected_capability="changed")).status_code == 409
    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from runs").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from jobs").fetchone()["n"] == 0


def test_member_owner_roles_revocation_csrf_cancel_and_scoped_publish(client, job_db) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    owner = _user(job_db, "node-publish-owner")
    other = _user(job_db, "node-publish-other")
    viewer = _user(job_db, "node-publish-viewer")
    outsider = _user(job_db, "node-publish-outsider")
    for user_id, role in ((owner, "editor"), (other, "editor"), (viewer, "viewer")):
        job_db.upsert_workspace_member(TARGET, user_id, role)
    scoped = _scoped(client, job_db, owner)
    session = _session(client, "node-publish-owner")
    other_session = _session(client, "node-publish-other")

    assert _create(_scoped(client, job_db, viewer), _action(draft), "viewer").status_code == 403
    assert _create(_scoped(client, job_db, outsider), _action(draft), "outsider").status_code == 404
    request = _create(scoped, _action(draft), "owner").json()["request"]
    assert _confirm(other_session, request).status_code == 404
    assert _cancel(other_session, request).status_code == 404
    session.headers.pop("x-agent-legion-request")
    assert _confirm(session, request).status_code == 403
    assert _cancel(session, request).status_code == 403
    session.headers["x-agent-legion-request"] = "1"
    direct = scoped.post(
        f"/api/workspaces/{TARGET}/nodes/{NODE}/code/publish",
        json={"expected_hash": draft["code_hash"]},
    )
    assert direct.status_code == 403
    job_db.upsert_workspace_member(TARGET, owner, "viewer")
    assert _confirm(session, request).status_code == 403
    job_db.delete_workspace_member(TARGET, owner)
    assert _confirm(session, request).status_code == 404
    assert NodeCodeService(job_db).get_effective_code(TARGET, TARGET, NODE)["code"] == CODE

    job_db.upsert_workspace_member(TARGET, owner, "editor")
    cancelled = _cancel(session, request)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["request"]["status"] == "cancelled"
    assert _confirm(session, request).status_code == 409
    replacement = _draft(job_db, OTHER_CODE)
    assert replacement["version"] == draft["version"]
    pending = _create(scoped, _action(replacement), "after-cancel").json()["request"]
    confirmed = _confirm(session, pending)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["request"]["result"]["node_code_hash"] == replacement["code_hash"]
    assert _confirm(other_session, pending).status_code == 404


@pytest.mark.parametrize("node_key", ["missing", "start"])
def test_create_rejects_unknown_and_start_nodes(client, job_db, node_key: str) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    before = _versions(job_db)
    action = dict(_action(draft), node_key=node_key)

    response = _create(scoped, action, f"invalid-{node_key}")

    assert response.status_code == 404, response.text
    assert _versions(job_db) == before


def test_create_rejects_agent_capability_mismatch_and_wrong_or_missing_draft(
    client, job_db
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    before = _versions(job_db)

    assert _create(scoped, _action(draft, "changed"), "capability").status_code == 409
    assert (
        _create(scoped, dict(_action(draft), expected_draft_hash="0" * 64), "hash").status_code
        == 409
    )
    WorkflowRevisionService(job_db).publish_workspace_revision(
        TARGET, _definition(node_type="agent")
    )
    assert _create(scoped, _action(draft), "agent").status_code == 404
    assert _versions(job_db) == before

    WorkflowRevisionService(job_db).publish_workspace_revision(TARGET, _definition())
    NodeCodeService(job_db).archive_all(TARGET, TARGET, NODE)
    assert _create(scoped, _action(draft), "missing-draft").status_code == 409


@pytest.mark.parametrize("mutation", ["draft", "capability", "agent", "removed"])
def test_preflight_rejects_changes_without_publishing(client, job_db, mutation: str) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = _scoped(client, job_db, admin_id)
    request = _create(scoped, _action(draft), f"preflight-{mutation}").json()["request"]
    if mutation == "draft":
        _draft(job_db, OTHER_CODE)
    elif mutation == "capability":
        WorkflowRevisionService(job_db).publish_workspace_revision(
            TARGET, _definition(capability="changed")
        )
    elif mutation == "agent":
        WorkflowRevisionService(job_db).publish_workspace_revision(
            TARGET, _definition(node_type="agent")
        )
    else:
        WorkflowRevisionService(job_db).publish_workspace_revision(
            TARGET, _definition(include_node=False)
        )
    before = _versions(job_db)

    response = _confirm(client, request)

    assert response.status_code == (409 if mutation in {"draft", "capability"} else 404), (
        response.text
    )
    assert _versions(job_db) == before
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "pending"
