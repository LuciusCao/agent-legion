from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.app.auth import scoped_tokens
from server.app.routes.job_label_contracts import BatchAddJobLabelRequest
from tests.helpers import publish_builtin_revision

CSRF = {"x-agent-legion-request": "1"}


def _workspace(client, slug: str) -> str:
    workspace = client.app.state.job_db.create_workspace(slug)
    publish_builtin_revision(client.app.state.job_db, workspace["id"])
    return str(workspace["id"])


def _job(client, workspace_id: str, source_id: str, run_id: str = "") -> str:
    return str(
        client.app.state.job_db.create_job(
            workspace_id=workspace_id,
            workflow_key=workspace_id,
            source_type="question_id",
            source_id=source_id,
            run_id=run_id,
            title=source_id,
            node_keys=[],
        )["id"]
    )


def _add(client, workspace_id: str, payload: dict):
    return client.post(f"/api/workspaces/{workspace_id}/jobs/batch-add-label", json=payload)


def _member(client, workspace_id: str, username: str, role: str | None, csrf: bool = True):
    created = client.post(
        "/api/users",
        json={"username": username, "password": "member-pw"},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    user_id = str(created.json()["id"])
    if role is not None:
        client.app.state.job_db.upsert_workspace_member(workspace_id, user_id, role)
    member = client.__class__(client.app)
    login = member.post("/api/auth/login", json={"username": username, "password": "member-pw"})
    assert login.status_code == 200, login.text
    if csrf:
        member.headers["x-agent-legion-request"] = "1"
    return member, user_id


def _association_count(job_db) -> int:
    with job_db.read() as conn:
        return int(conn.execute("select count(*) as n from job_labels").fetchone()["n"])


def test_batch_add_label_is_sync_idempotent_and_does_not_use_batch_operations(client) -> None:
    workspace_id = _workspace(client, "label-route-success")
    first = _job(client, workspace_id, "first")
    second = _job(client, workspace_id, "second")
    job_db = client.app.state.job_db
    existing = job_db.add_job_labels(
        workspace_id, [second], "Batch-α", actor=job_db.get_user_credentials("admin")
    )
    before = job_db.get_job(first)

    response = _add(
        client,
        workspace_id,
        {"job_ids": [first, second, first], "label": "  Batch-α  "},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "label": "Batch-α",
        "label_id": existing.label_id,
        "selected_count": 2,
        "added_count": 1,
        "existing_count": 1,
    }
    assert job_db.list_job_labels(workspace_id, [first, second]) == {
        first: ["Batch-α"],
        second: ["Batch-α"],
    }
    after = job_db.get_job(first)
    assert before is not None and after is not None
    assert {key: after[key] for key in ("status", "updated_at", "execution_generation")} == {
        key: before[key] for key in ("status", "updated_at", "execution_generation")
    }
    with job_db.read() as conn:
        operations = int(
            conn.execute("select count(*) as n from job_batch_operations").fetchone()["n"]
        )
    assert operations == 0

    repeat = _add(client, workspace_id, {"job_ids": [first, second], "label": "Batch-α"})
    assert repeat.status_code == 200
    assert repeat.json()["added_count"] == 0
    assert repeat.json()["existing_count"] == 2
    assert _association_count(job_db) == 2


@pytest.mark.parametrize("bad_kind", ["unknown", "foreign", "internal"])
def test_unknown_foreign_and_internal_targets_share_404_and_zero_writes(client, bad_kind) -> None:
    workspace_id = _workspace(client, f"label-route-{bad_kind}")
    valid = _job(client, workspace_id, "valid")
    bad = "missing-job"
    if bad_kind == "foreign":
        foreign_workspace = _workspace(client, "label-route-foreign-ws")
        bad = _job(client, foreign_workspace, "foreign")
    elif bad_kind == "internal":
        run = client.app.state.job_db.create_run(
            workspace_id,
            "run_expansion_planning",
            {"case": "label-route"},
            workspace_id=workspace_id,
        )
        bad = _job(client, workspace_id, "internal", str(run["id"]))

    response = _add(client, workspace_id, {"job_ids": [valid, bad], "label": "Batch"})
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Job not found"
    assert _association_count(client.app.state.job_db) == 0


@pytest.mark.parametrize(
    "payload",
    [
        {"job_ids": [], "label": "Batch"},
        {"job_ids": [f"job-{index}" for index in range(501)], "label": "Batch"},
        {"job_ids": ["job"], "label": "   "},
        {"job_ids": ["job"], "label": "x" * 81},
        {"job_ids": ["job"], "label": "bad\nlabel"},
        {"job_ids": ["job"], "label": "bad\u0085label"},
        {"job_ids": ["job"], "label": "Batch", "filter": {}},
        {"job_ids": ["job"], "label": "Batch", "exclude_ids": []},
        {"job_ids": ["job"], "label": "Batch", "allMatching": True},
        {"job_ids": ["job"], "label": "Batch", "unexpected": True},
    ],
)
def test_batch_add_label_rejects_invalid_or_widened_payloads(client, payload) -> None:
    workspace_id = _workspace(client, "label-route-validation")
    response = _add(client, workspace_id, payload)
    assert response.status_code == 422, response.text
    assert _association_count(client.app.state.job_db) == 0


def test_label_contract_trims_only_whitespace_and_preserves_unicode_identity() -> None:
    request = BatchAddJobLabelRequest(job_ids=["job"], label="  é e\u0301 Batch  ")
    assert request.label == "é e\u0301 Batch"
    with pytest.raises(ValidationError):
        BatchAddJobLabelRequest(job_ids=["job"], label="ok", extra=True)


def test_viewer_non_member_editor_csrf_and_membership_revocation(client) -> None:
    workspace_id = _workspace(client, "label-route-roles")
    job_id = _job(client, workspace_id, "one")
    client.app.state.job_db.add_job_labels(
        workspace_id,
        [job_id],
        "Batch",
        actor=client.app.state.job_db.get_user_credentials("admin"),
    )

    viewer, _ = _member(client, workspace_id, "label-viewer", "viewer")
    assert (
        viewer.get(f"/api/workspaces/{workspace_id}/jobs/snapshot?label=Batch").status_code == 200
    )
    assert _add(viewer, workspace_id, {"job_ids": [job_id], "label": "Other"}).status_code == 403

    outsider, _ = _member(client, workspace_id, "label-outsider", None)
    assert _add(outsider, workspace_id, {"job_ids": [job_id], "label": "Other"}).status_code == 404

    editor, editor_id = _member(client, workspace_id, "label-editor", "editor", csrf=False)
    assert _add(editor, workspace_id, {"job_ids": [job_id], "label": "Other"}).status_code == 403
    editor.headers["x-agent-legion-request"] = "1"
    assert _add(editor, workspace_id, {"job_ids": [job_id], "label": "Other"}).status_code == 200
    client.app.state.job_db.delete_workspace_member(workspace_id, editor_id)
    assert _add(editor, workspace_id, {"job_ids": [job_id], "label": "Third"}).status_code == 404
    assert client.app.state.job_db.list_job_labels(workspace_id, [job_id])[job_id] == [
        "Batch",
        "Other",
    ]


def test_anonymous_and_scoped_identities_are_refused(client, anon_client) -> None:
    workspace_id = _workspace(client, "label-route-anonymous")
    job_id = _job(client, workspace_id, "one")
    payload = {"job_ids": [job_id], "label": "Batch"}
    assert _add(anon_client, workspace_id, payload).status_code == 401

    job_db = client.app.state.job_db
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    token = scoped_tokens.mint_scoped_token(job_db, admin_id, workspace_id=workspace_id)
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    assert _add(scoped, workspace_id, payload).status_code == 403
    assert _association_count(job_db) == 0

    scoped_tokens.revoke_scoped_token(job_db, token)
    assert _add(scoped, workspace_id, payload).status_code == 401
