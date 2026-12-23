"""Authoritative acceptance reads for unresolved node-code publish requests."""

from __future__ import annotations

import pytest

from server.app.auth import scoped_tokens
from server.app.services.node_codes import NodeCodeService
from server.app.services.workflow_revisions import WorkflowRevisionService
from server.app.workflows.definition import workflow_definition_from_dict

TARGET = "node-publish-acceptance-read"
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


def _read(client, request_id: str):
    return client.get(f"/api/workspaces/{TARGET}/studio-chat/action-requests/{request_id}")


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


def test_confirming_read_returns_original_acceptance_after_later_publish(
    client, job_db, monkeypatch
) -> None:
    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "acceptance-read-replay").json()["request"]
    app_db = client.app.state.job_db
    original_resolve = app_db.resolve_studio_agent_action_request

    def crash_resolve(*args, **kwargs):
        raise RuntimeError("resolve failed after acceptance")

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
    with pytest.raises(RuntimeError, match="resolve failed after acceptance"):
        _confirm(client, request)
    assert job_db.get_studio_agent_node_code_acceptance(str(request["id"])) is not None
    later = _draft(job_db, OTHER_CODE)
    NodeCodeService(job_db).publish(TARGET, TARGET, NODE, later["code_hash"])
    before_recovery = _versions(job_db)

    current = _read(client, request["id"])
    assert current.status_code == 200, current.text
    unresolved = current.json()["request"]
    assert unresolved["status"] == "confirming"
    assert unresolved["result"] is not None
    assert {
        key: unresolved["result"][key]
        for key in ("node_key", "node_code_version", "node_code_hash")
    } == {
        "node_key": NODE,
        "node_code_version": draft["version"],
        "node_code_hash": draft["code_hash"],
    }
    assert unresolved["result"]["node_code_version"] != later["version"]

    monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original_resolve)
    _expire_lease(job_db, request["id"])
    recovered = _confirm(client, unresolved)

    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["request"]["result"] == unresolved["result"]
    assert _versions(job_db) == before_recovery
    assert (
        NodeCodeService(job_db).get_effective_code(TARGET, TARGET, NODE)["code_hash"]
        == later["code_hash"]
    )
    confirmed = recovered.json()["request"]
    replayed = _confirm(client, confirmed)
    assert replayed.status_code == 200, replayed.text
    assert replayed.json()["request"]["result"] == confirmed["result"]
    assert _versions(job_db) == before_recovery


def test_confirming_read_without_acceptance_keeps_result_null(client, job_db, monkeypatch) -> None:
    from server.app.services.studio_agent_node_codes import StudioAgentNodeCodeTools

    _workspace(job_db)
    draft = _draft(job_db)
    scoped = _scoped(client, job_db)
    request = _create(scoped, _action(draft), "acceptance-read-missing").json()["request"]
    monkeypatch.setattr(
        StudioAgentNodeCodeTools,
        "execute",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("before publish")),
    )
    with pytest.raises(RuntimeError, match="before publish"):
        _confirm(client, request)
    NodeCodeService(job_db).publish(TARGET, TARGET, NODE, draft["code_hash"])
    before_recovery = _versions(job_db)
    assert job_db.get_studio_agent_node_code_acceptance(str(request["id"])) is None

    current = _read(client, request["id"])
    assert current.status_code == 200, current.text
    unresolved = current.json()["request"]
    assert unresolved["status"] == "confirming"
    assert unresolved["result"] is None

    _expire_lease(job_db, request["id"])
    rejected = _confirm(client, unresolved)
    assert rejected.status_code == 409, rejected.text
    assert job_db.get_studio_agent_action_request(request["id"])["status"] == "confirming"
    assert _versions(job_db) == before_recovery
