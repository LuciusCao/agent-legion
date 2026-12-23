from __future__ import annotations

from server.app.auth import scoped_tokens
from tests.helpers import publish_builtin_revision

CSRF = {"x-agent-legion-request": "1"}
PALETTE = ["blue", "orange", "green", "purple", "red", "teal", "pink", "brown"]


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


def _member(client, workspace_id: str, username: str, role: str | None, csrf: bool = True):
    created = client.post(
        "/api/users", json={"username": username, "password": "member-pw"}, headers=CSRF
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


def _create(client, workspace_id: str, name: str = "Batch", color: str | None = None):
    payload = {"name": name}
    if color is not None:
        payload["color"] = color
    return client.post(f"/api/workspaces/{workspace_id}/job-labels", json=payload)


def test_catalog_crud_batch_projection_and_visible_counts(client) -> None:
    workspace_id = _workspace(client, "catalog-api")
    first = _job(client, workspace_id, "first")
    second = _job(client, workspace_id, "second")
    empty = client.get(f"/api/workspaces/{workspace_id}/job-labels")
    assert empty.status_code == 200
    assert empty.json() == {"labels": [], "palette": PALETTE}

    created = _create(client, workspace_id, "  Batch  ")
    assert created.status_code == 201, created.text
    label = created.json()
    assert label["name"] == "Batch" and label["color"] == "blue"
    assert label["job_count"] == 0
    label_id = label["id"]
    assert _create(client, workspace_id, " Batch ", "red").status_code == 409
    assert _create(client, workspace_id, "batch", "red").status_code == 201
    assert _create(client, workspace_id, "é", "teal").status_code == 201
    assert _create(client, workspace_id, "e\u0301", "pink").status_code == 201

    added = client.post(
        f"/api/workspaces/{workspace_id}/jobs/batch-add-label",
        json={"job_ids": [second, first, first], "label_id": label_id},
    )
    assert added.status_code == 200, added.text
    assert added.json() == {
        "label": "Batch",
        "label_id": label_id,
        "selected_count": 2,
        "added_count": 2,
        "existing_count": 0,
    }
    conflict = client.post(
        f"/api/workspaces/{workspace_id}/jobs/batch-add-label",
        json={"job_ids": [first], "label": "Batch", "color": "red"},
    )
    assert conflict.status_code == 409

    patched = client.patch(
        f"/api/workspaces/{workspace_id}/job-labels/{label_id}",
        json={"name": "Renamed", "color": "purple"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["id"] == label_id
    assert patched.json()["job_count"] == 2
    snapshot = client.get(f"/api/workspaces/{workspace_id}/jobs/snapshot?label=Renamed")
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()["total"] == 2
    assert {job["id"] for job in snapshot.json()["jobs"]} == {first, second}
    for job in snapshot.json()["jobs"]:
        assert job["labels"] == ["Renamed"]
        assert job["label_details"] == [{"id": label_id, "name": "Renamed", "color": "purple"}]
    facets = client.get(f"/api/workspaces/{workspace_id}/jobs/facets")
    assert facets.json()["label_counts"]["Renamed"] == 2
    assert facets.json()["label_colors"]["Renamed"] == "purple"

    removed = client.delete(f"/api/workspaces/{workspace_id}/jobs/{first}/labels/{label_id}")
    assert removed.status_code == 200, removed.text
    assert removed.json()["removed"] is True
    assert removed.json()["label"]["job_count"] == 1
    assert client.get(f"/api/jobs/{first}").status_code == 200
    repeated = client.delete(f"/api/workspaces/{workspace_id}/jobs/{first}/labels/{label_id}")
    assert repeated.status_code == 200
    assert repeated.json()["removed"] is False

    deleted = client.delete(f"/api/workspaces/{workspace_id}/job-labels/{label_id}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {"id": label_id, "removed_job_count": 1}
    assert client.get(f"/api/jobs/{first}").status_code == 200
    assert client.get(f"/api/jobs/{second}").status_code == 200
    remaining = client.get(f"/api/workspaces/{workspace_id}/job-labels").json()["labels"]
    assert label_id not in {item["id"] for item in remaining}


def test_catalog_viewer_read_write_role_csrf_and_membership_checks(client, anon_client) -> None:
    workspace_id = _workspace(client, "catalog-api-roles")
    job_id = _job(client, workspace_id, "one")
    label = _create(client, workspace_id).json()
    viewer, _ = _member(client, workspace_id, "catalog-api-viewer", "viewer")
    assert viewer.get(f"/api/workspaces/{workspace_id}/job-labels").status_code == 200
    assert _create(viewer, workspace_id, "Viewer").status_code == 403
    outsider, _ = _member(client, workspace_id, "catalog-api-outsider", None)
    assert outsider.get(f"/api/workspaces/{workspace_id}/job-labels").status_code == 404
    assert _create(outsider, workspace_id, "Outsider").status_code == 404
    editor, editor_id = _member(client, workspace_id, "catalog-api-editor", "editor", csrf=False)
    assert _create(editor, workspace_id, "Editor").status_code == 403
    editor.headers["x-agent-legion-request"] = "1"
    assert _create(editor, workspace_id, "Editor").status_code == 201
    client.app.state.job_db.delete_workspace_member(workspace_id, editor_id)
    assert _create(editor, workspace_id, "Revoked").status_code == 404
    assert anon_client.get(f"/api/workspaces/{workspace_id}/job-labels").status_code == 401
    assert client.app.state.job_db.list_job_labels(workspace_id, [job_id]) == {job_id: []}
    assert label["job_count"] == 0


def test_cross_workspace_ids_and_invalid_payloads_do_not_leak_or_mutate(client) -> None:
    workspace_id = _workspace(client, "catalog-api-scope")
    foreign_workspace = _workspace(client, "catalog-api-scope-foreign")
    job_id = _job(client, workspace_id, "one")
    foreign_job = _job(client, foreign_workspace, "foreign")
    foreign_label = _create(client, foreign_workspace, "Foreign").json()
    base = f"/api/workspaces/{workspace_id}"
    assert client.delete(f"{base}/job-labels/{foreign_label['id']}").status_code == 404
    assert (
        client.post(
            f"{base}/jobs/batch-add-label",
            json={"job_ids": [job_id], "label_id": foreign_label["id"]},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"{base}/jobs/batch-add-label",
            json={"job_ids": [job_id, foreign_job], "label": "Local"},
        ).status_code
        == 404
    )
    assert client.delete(f"{base}/jobs/{job_id}/labels/{foreign_label['id']}").status_code == 404
    assert client.app.state.job_db.list_job_labels(workspace_id, [job_id]) == {job_id: []}

    invalid_requests = [
        ({"job_ids": [job_id]}, "batch"),
        ({"job_ids": [job_id], "label": "Batch", "label_id": "id"}, "batch"),
        ({"job_ids": [job_id], "label_id": "id", "color": "blue"}, "batch"),
        ({"job_ids": [job_id], "label": "bad\u0085label"}, "batch"),
        ({"job_ids": [job_id], "label": "x" * 81}, "batch"),
    ]
    for payload, _ in invalid_requests:
        assert client.post(f"{base}/jobs/batch-add-label", json=payload).status_code == 422
    for payload in (
        {"name": "   "},
        {"name": "bad\u0085label"},
        {"name": "x" * 81},
        {"name": "Batch", "color": "#1976d2"},
        {"name": "Batch", "extra": True},
    ):
        assert client.post(f"{base}/job-labels", json=payload).status_code == 422
    assert client.patch(f"{base}/job-labels/{foreign_label['id']}", json={}).status_code == 422


def test_scoped_identity_can_read_catalog_but_cannot_write(client) -> None:
    workspace_id = _workspace(client, "catalog-api-scoped-get")
    job_id = _job(client, workspace_id, "one")
    _create(client, workspace_id)
    admin_id = str(client.app.state.job_db.get_user_credentials("admin")["id"])
    token = scoped_tokens.mint_scoped_token(
        client.app.state.job_db, admin_id, workspace_id=workspace_id
    )
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"

    assert scoped.get(f"/api/workspaces/{workspace_id}/jobs/snapshot").status_code == 200
    assert scoped.get(f"/api/workspaces/{workspace_id}/job-labels").status_code == 200
    assert _create(scoped, workspace_id, "Scoped").status_code == 403
    assert (
        scoped.post(
            f"/api/workspaces/{workspace_id}/jobs/batch-add-label",
            json={"job_ids": [job_id], "label": "Scoped"},
        ).status_code
        == 403
    )


def test_search_page_and_facets_are_unambiguous_with_label_catalog_join(client) -> None:
    workspace_id = _workspace(client, "catalog-api-search")
    matching = _job(client, workspace_id, "needle-title")
    _job(client, workspace_id, "other")
    foreign_workspace = _workspace(client, "catalog-api-search-foreign")
    _job(client, foreign_workspace, "needle-title")
    base = f"/api/workspaces/{workspace_id}"

    for search in (matching[-16:], matching, "NEEDLE-TITLE"):
        page = client.get(f"{base}/jobs/snapshot", params={"search": search})
        assert page.status_code == 200, page.text
        assert page.json()["total"] == 1
        assert [job["id"] for job in page.json()["jobs"]] == [matching]
        facets = client.get(f"{base}/jobs/facets", params={"search": search})
        assert facets.status_code == 200, facets.text
        assert facets.json()["total"] == 1
    assert client.get(f"{base}/job-labels").json()["labels"] == []

    added = client.post(
        f"{base}/jobs/batch-add-label",
        json={"job_ids": [matching], "label": "red"},
    )
    assert added.status_code == 200, added.text
    filtered = client.get(
        f"{base}/jobs/snapshot", params={"search": matching[-16:], "label": "red"}
    )
    assert filtered.status_code == 200, filtered.text
    assert filtered.json()["total"] == 1
    assert filtered.json()["next_cursor"] is None
    facets = client.get(f"{base}/jobs/facets", params={"search": matching[-16:], "label": "red"})
    assert facets.status_code == 200, facets.text
    assert facets.json()["total"] == 1
    assert facets.json()["label_counts"] == {"red": 1}


def test_catalog_job_count_excludes_internal_planning_jobs(client) -> None:
    workspace_id = _workspace(client, "catalog-api-internal")
    visible = _job(client, workspace_id, "visible")
    label = _create(client, workspace_id).json()
    run = client.app.state.job_db.create_run(
        workspace_id,
        "run_expansion_planning",
        {"case": "catalog-api"},
        workspace_id=workspace_id,
    )
    internal = _job(client, workspace_id, "internal", str(run["id"]))
    with client.app.state.job_db.write() as conn:
        conn.execute(
            "insert into job_labels(job_id, label, label_id) values (%s, 'Batch', %s)",
            (internal, label["id"]),
        )
        conn.execute(
            "insert into job_labels(job_id, label, label_id) values (%s, 'Batch', %s)",
            (visible, label["id"]),
        )
    catalog = client.get(f"/api/workspaces/{workspace_id}/job-labels").json()["labels"]
    assert catalog[0]["job_count"] == 1
    assert (
        client.delete(
            f"/api/workspaces/{workspace_id}/jobs/{internal}/labels/{label['id']}"
        ).status_code
        == 404
    )
    assert client.app.state.job_db.get_job(internal) is not None
