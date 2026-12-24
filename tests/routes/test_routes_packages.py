import base64
import inspect
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server.app.jobs.queries.workspace_package_history import WorkspacePackageHistoryQueriesMixin
from server.app.routes.packages import create_packages_router
from server.app.services.job_packages import JobPackageService, WorkspacePackageLockedError
from server.app.storage_paths import resolve_job_dir
from tests.fakes.storage import FakeObjectStorage
from tests.helpers import publish_legacy_intake_revision
from tests.routes.shared_resources.helpers import create_user
from tests.services.artifact_release.release_package_helpers import (
    create_job,
    put_artifact,
    set_manifest,
)


@pytest.fixture
def workspace_client(client_factory, monkeypatch):
    """Provide a helper to create workspaces/jobs."""
    # Private app per test: these tests assert on exact file counts under the
    # app data_dir, and workspace ids are name-derived, so the worker-session
    # shared app's data_dir residue would leak between identically-named
    # workspaces across tests/files.
    with client_factory(fresh=True) as client:
        yield client


def _create_completed_job(client: TestClient, workspace_id: str, question_id: str = "Q001"):
    # The demo workflow no longer declares intake modes (#154); publish the
    # legacy-intake variant so the job-batches path resolves direct_ids.
    publish_legacy_intake_revision(client.app.state.job_db, workspace_id)
    client.app.state.job_artifact_objects.storage = FakeObjectStorage()
    set_manifest(client.app.state.job_db, workspace_id, ["knowledge_point.json"])
    created = client.post(
        f"/api/workspaces/{workspace_id}/job-batches",
        json={
            "workflow_key": workspace_id,
            "entity": "question",
            "source_kind": "direct_ids",
            "knowledge_point_ids": [question_id],
        },
    )
    assert created.status_code == 200
    job = created.json()["jobs"][0]
    job_id = job["id"]

    # Write a minimal artifact so workspace packaging has something to archive.
    job_db = client.app.state.job_db
    record = job_db.get_job(job_id)
    storage_dir = resolve_job_dir(record, client.app.state.settings.jobs_dir)
    storage_dir.mkdir(parents=True, exist_ok=True)
    (storage_dir / "knowledge_point.json").write_text('{"question_id":"' + question_id + '"}')

    # There is no public "force complete" endpoint, so mutate the job status
    # directly through the internal DB handle.
    job_db.update_job_status(job_id, "completed")
    return job_id


def test_list_workspace_packages_empty_for_new_workspace(workspace_client):
    ws = workspace_client.post(
        "/api/workspaces",
        json={"id": "empty_packages_ws", "name": "Empty Packages WS"},
    )
    assert ws.status_code == 200
    ws_id = ws.json()["workspace"]["id"]

    response = workspace_client.get(f"/api/workspaces/{ws_id}/packages")
    assert response.status_code == 200
    assert response.json() == {"packages": [], "next_cursor": None}


def test_create_workspace_package_job_accepted(workspace_client):
    ws = workspace_client.post(
        "/api/workspaces",
        json={"id": "package_job_ws", "name": "Package Job WS"},
    )
    ws_id = ws.json()["workspace"]["id"]
    job_id = _create_completed_job(workspace_client, ws_id, "Q101")

    response = workspace_client.post(
        f"/api/workspaces/{ws_id}/jobs/package",
        json={"job_ids": [job_id]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["results"][0]["reason_code"] is None, body["results"][0]
    assert body["succeeded_count"] == 1, body
    assert body["failed_count"] == 0
    assert body["results"][0]["status"] == "succeeded"
    assert body["package_filename"]
    assert body["download_url"]

    settings = workspace_client.app.state.settings
    workspace_packages_dir = settings.packages_dir / f"workspace-{ws_id}"
    zip_files = [p for p in workspace_packages_dir.iterdir() if p.suffix == ".zip"]
    assert len(zip_files) == 1
    assert zip_files[0].stat().st_size > 0


def test_create_workspace_package_job_rejects_no_job_ids(workspace_client):
    ws = workspace_client.post(
        "/api/workspaces",
        json={"id": "education_video_problems_generation", "name": "No Jobs WS"},
    )
    ws_id = ws.json()["workspace"]["id"]

    response = workspace_client.post(
        f"/api/workspaces/{ws_id}/jobs/package",
        json={"job_ids": []},
    )
    assert response.status_code == 400
    assert "job_ids" in response.json()["detail"].lower()


def test_create_workspace_package_job_rejects_incomplete_jobs(workspace_client):
    ws = workspace_client.post(
        "/api/workspaces",
        json={"id": "incomplete_ws", "name": "Incomplete WS"},
    )
    ws_id = ws.json()["workspace"]["id"]

    publish_legacy_intake_revision(workspace_client.app.state.job_db, ws_id)
    created = workspace_client.post(
        f"/api/workspaces/{ws_id}/job-batches",
        json={
            "workflow_key": ws_id,
            "entity": "question",
            "source_kind": "direct_ids",
            "knowledge_point_ids": ["Q201"],
        },
    )
    job_id = created.json()["jobs"][0]["id"]
    # Leave job status as queued (not completed).

    response = workspace_client.post(
        f"/api/workspaces/{ws_id}/jobs/package",
        json={"job_ids": [job_id]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["succeeded_count"] == 0
    assert body["failed_count"] == 1
    assert body["results"][0]["reason_code"] == "not_completed"


def test_workspace_package_download_rejects_path_traversal(workspace_client):
    ws = workspace_client.post(
        "/api/workspaces",
        json={"id": "education_video_problems_generation", "name": "Traverse WS"},
    )
    ws_id = ws.json()["workspace"]["id"]

    response = workspace_client.get(f"/api/workspaces/{ws_id}/packages/%2e%2e/%2e%2e/etc/passwd")
    assert response.status_code == 404

    response = workspace_client.get(f"/api/workspaces/{ws_id}/packages/foo/bar/../baz")
    assert response.status_code == 404

    response = workspace_client.get(f"/api/workspaces/{ws_id}/packages/%2fetc%2fpasswd")
    assert response.status_code == 404


def test_workspace_package_download_rejects_subdirectory(workspace_client, tmp_path):
    ws = workspace_client.post(
        "/api/workspaces",
        json={"id": "education_video_problems_generation", "name": "Subdir WS"},
    )
    ws_id = ws.json()["workspace"]["id"]

    packages_dir = workspace_client.app.state.settings.packages_dir / f"workspace-{ws_id}"
    nested = packages_dir / "sub" / "bad.zip"
    nested.parent.mkdir(parents=True, exist_ok=True)
    nested.write_text("fake", encoding="utf-8")

    response = workspace_client.get(f"/api/workspaces/{ws_id}/packages/sub/bad.zip")
    assert response.status_code == 404


def test_workspace_package_lifecycle_rename_lock_delete(workspace_client):
    ws = workspace_client.post(
        "/api/workspaces",
        json={"id": "lifecycle_ws", "name": "Lifecycle WS"},
    )
    ws_id = ws.json()["workspace"]["id"]
    job_id = _create_completed_job(workspace_client, ws_id, "Q501")

    create_resp = workspace_client.post(
        f"/api/workspaces/{ws_id}/jobs/package", json={"job_ids": [job_id]}
    )
    assert create_resp.status_code == 200

    list_resp = workspace_client.get(f"/api/workspaces/{ws_id}/packages")
    assert list_resp.status_code == 200
    packages = list_resp.json()["packages"]
    assert len(packages) == 1
    pkg_id = packages[0]["id"]
    assert packages[0]["kind"] == "immutable"
    assert packages[0]["video_count"] == 1
    assert packages[0]["size_bytes"] > 0

    patch_resp = workspace_client.patch(
        f"/api/workspaces/{ws_id}/packages/{pkg_id}", json={"name": "Renamed"}
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["name"] == "Renamed"

    lock_resp = workspace_client.patch(
        f"/api/workspaces/{ws_id}/packages/{pkg_id}", json={"locked": True}
    )
    assert lock_resp.status_code == 200
    assert lock_resp.json()["locked"] is True

    del_resp = workspace_client.delete(f"/api/workspaces/{ws_id}/packages/{pkg_id}")
    assert del_resp.status_code == 400
    assert "locked" in del_resp.json()["detail"].lower()

    workspace_client.patch(f"/api/workspaces/{ws_id}/packages/{pkg_id}", json={"locked": False})
    del_resp = workspace_client.delete(f"/api/workspaces/{ws_id}/packages/{pkg_id}")
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] is True

    list_resp = workspace_client.get(f"/api/workspaces/{ws_id}/packages")
    assert list_resp.json()["packages"] == []


def test_create_packages_router_builds_default_job_package_service(job_db, settings):
    router = create_packages_router(job_db, settings)
    assert any(
        getattr(route, "path", "") == "/workspaces/{workspace_id}/packages"
        for route in router.routes
    )


def test_list_workspace_packages_skips_bad_paths(workspace_client):
    ws = workspace_client.post(
        "/api/workspaces",
        json={"id": "bad_paths_ws", "name": "Bad Paths WS"},
    )
    assert ws.status_code == 200
    ws_id = ws.json()["workspace"]["id"]

    job_db = workspace_client.app.state.job_db
    job_db.insert_workspace_package(ws_id, "../escaped.zip", name="Escaped")
    job_db.insert_workspace_package(ws_id, "packages/not-in-workspace.zip", name="Outside")
    job_db.insert_workspace_package(
        ws_id, f"packages/workspace-{ws_id}/ok.zip", name="OK", job_count=2, size_bytes=10
    )

    response = workspace_client.get(f"/api/workspaces/{ws_id}/packages")
    assert response.status_code == 200
    packages = response.json()["packages"]
    assert len(packages) == 1
    assert packages[0]["name"] == "OK"
    assert packages[0]["kind"] == "legacy"
    assert packages[0]["video_count"] == 2
    returned_path = Path(packages[0]["path"])
    assert returned_path.is_absolute()
    assert returned_path.as_posix().endswith(f"packages/workspace-{ws_id}/ok.zip")


def test_delete_workspace_package_not_found(client):
    response = client.delete("/api/workspaces/ws-x/packages/99999")
    assert response.status_code == 404


def test_update_workspace_package_not_found(client):
    response = client.patch("/api/workspaces/ws-x/packages/99999", json={"name": "New"})
    assert response.status_code == 404


def test_update_workspace_package_locked_returns_400(client, monkeypatch):
    def raise_locked(self, workspace_id, package_id, **_kwargs):
        raise WorkspacePackageLockedError("Package is locked")

    monkeypatch.setattr(JobPackageService, "update_workspace_package", raise_locked)

    response = client.patch("/api/workspaces/ws-x/packages/1", json={"name": "New"})
    assert response.status_code == 400
    assert "locked" in response.json()["detail"].lower()


def _workspace(client, workspace_id: str) -> None:
    response = client.post("/api/workspaces", json={"id": workspace_id, "name": "Identity"})
    assert response.status_code == 200, response.text


def _ready_job(client, workspace: str):
    storage = FakeObjectStorage()
    client.app.state.job_artifact_objects.storage = storage
    job = create_job(client.app.state.job_db, workspace, "identity-job")
    put_artifact(client.app.state.job_db, storage, job, b"identity")
    set_manifest(client.app.state.job_db, workspace, ["result.json"])
    return job


def _create(client, workspace: str, job_id: str, **overrides):
    payload = {"job_ids": [job_id], "idempotency_key": "identity-create"}
    payload.update(overrides)
    return client.post(
        f"/api/workspaces/{workspace}/jobs/package",
        content=json.dumps(payload, ensure_ascii=True, separators=(",", ":")),
        headers={"content-type": "application/json"},
    )


def test_create_name_sync_idempotency_rename_and_duplicate(client) -> None:
    workspace = "identity-api-create"
    _workspace(client, workspace)
    job = _ready_job(client, workspace)
    request = {"name": "  原始🚀e\u0301  "}

    created = _create(client, workspace, str(job["id"]), **request)
    assert created.status_code == 200, created.text
    package_id = created.json()["package_id"]
    assert isinstance(package_id, int) and package_id > 0
    detail_url = f"/api/workspaces/{workspace}/packages/{package_id}"
    detail = client.get(detail_url)
    assert detail.status_code == 200
    assert detail.json()["id"] == package_id
    assert detail.json()["name"] == "原始🚀e\u0301"

    renamed = client.patch(detail_url, json={"name": "后续改名"})
    assert renamed.status_code == 200, renamed.text
    replay = _create(client, workspace, str(job["id"]), **request)
    assert replay.status_code == 200, replay.text
    assert replay.json()["package_id"] == package_id
    assert client.get(detail_url).json()["name"] == "后续改名"

    conflict = _create(client, workspace, str(job["id"]), name="不同名称")
    assert conflict.status_code == 409, conflict.text
    duplicate = _create(
        client,
        workspace,
        str(job["id"]),
        name="原始🚀e\u0301",
        idempotency_key="identity-duplicate",
    )
    assert duplicate.status_code == 200, duplicate.text
    assert duplicate.json()["package_id"] != package_id


@pytest.mark.parametrize(
    "name",
    ["界" * 121, "bad\x00name", "bad\x1fname", "bad\ud800name"],
)
def test_create_and_patch_reject_invalid_names(client, name: str) -> None:
    workspace = "identity-api-validation"
    _workspace(client, workspace)
    job = _ready_job(client, workspace)

    created = _create(client, workspace, str(job["id"]), name=name)
    assert created.status_code == 422, created.text
    valid = _create(client, workspace, str(job["id"]), name="Valid")
    assert valid.status_code == 200, valid.text
    patched = client.patch(
        f"/api/workspaces/{workspace}/packages/{valid.json()['package_id']}",
        content=json.dumps({"name": name}, ensure_ascii=True),
        headers={"content-type": "application/json"},
    )
    assert patched.status_code == 422, patched.text


def test_create_null_blank_and_exact_120_names(client) -> None:
    workspace = "identity-api-defaults"
    _workspace(client, workspace)
    job = _ready_job(client, workspace)
    job_id = str(job["id"])

    explicit_null = _create(client, workspace, job_id, name=None)
    blank = _create(client, workspace, job_id, name=" \u3000\t", idempotency_key="identity-blank")
    exact = _create(
        client,
        workspace,
        job_id,
        name="🚀" + "界" * 119,
        idempotency_key="identity-120",
    )

    assert explicit_null.status_code == blank.status_code == exact.status_code == 200
    rows = client.app.state.job_db.list_workspace_packages(workspace, limit=10)
    by_id = {int(row["id"]): row for row in rows}
    assert by_id[explicit_null.json()["package_id"]]["name"] == "批次 (1个任务)"
    assert by_id[blank.json()["package_id"]]["name"] == ""
    assert len(by_id[exact.json()["package_id"]]["name"]) == 120


def test_async_accept_and_poll_expose_new_package_id(client, monkeypatch) -> None:
    workspace = "identity-api-async"
    _workspace(client, workspace)
    job = _ready_job(client, workspace)
    monkeypatch.setattr(
        "server.app.services.release_package_dispatch.should_enqueue", lambda _size: True
    )

    accepted = _create(client, workspace, str(job["id"]), name="异步批次")
    assert accepted.status_code == 202, accepted.text
    operation = accepted.json()["operation"]
    package_id = operation["package_id"]
    assert isinstance(package_id, int) and package_id > 0
    package = client.app.state.job_db.get_workspace_package(workspace, package_id)
    assert package["name"] == "异步批次"

    polled = client.get(f"/api/workspaces/{workspace}/job-batch-operations/{operation['id']}")
    assert polled.status_code == 200, polled.text
    assert polled.json()["package_id"] == package_id
    assert polled.json()["kind"] == "package"


def test_patch_returns_actual_combined_row_and_clears_name(client) -> None:
    workspace = "identity-api-patch"
    _workspace(client, workspace)
    job = _ready_job(client, workspace)
    created = _create(client, workspace, str(job["id"]), name="Before")
    package_id = created.json()["package_id"]
    url = f"/api/workspaces/{workspace}/packages/{package_id}"

    updated = client.patch(url, json={"name": "  After🚀  ", "locked": True})
    assert updated.status_code == 200, updated.text
    assert updated.json()["id"] == package_id
    assert updated.json()["name"] == "After🚀"
    assert updated.json()["locked"] is True
    assert updated.json()["updated_at"]

    lock_only = client.patch(url, json={"locked": False})
    assert lock_only.status_code == 200, lock_only.text
    assert lock_only.json()["name"] == "After🚀"
    assert lock_only.json()["locked"] is False
    cleared = client.patch(url, json={"name": " \u3000\t"})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["name"] == ""
    assert client.get(url).json()["name"] == ""


def _legacy_package(job_db, workspace: str, name: str, *, created_at: str | None = None) -> int:
    if created_at is None:
        return job_db.insert_workspace_package(workspace, "", name=name)
    with job_db.write() as conn:
        row = conn.execute(
            "insert into workspace_packages(workspace_id, path, name, created_at)"
            " values (%s, '', %s, %s) returning id",
            (workspace, name, created_at),
        ).fetchone()
    return int(row["id"])


def _ids(response) -> list[int]:
    assert response.status_code == 200, response.text
    return [int(row["id"]) for row in response.json()["packages"]]


def test_list_search_escapes_like_and_scopes_exact_id(client) -> None:
    workspace = "identity-api-search"
    other = "identity-api-search-other"
    _workspace(client, workspace)
    _workspace(client, other)
    job_db = client.app.state.job_db
    percent = _legacy_package(job_db, workspace, "100% real")
    percent_decoy = _legacy_package(job_db, workspace, "1000 real")
    underscore = _legacy_package(job_db, workspace, "under_score")
    underscore_decoy = _legacy_package(job_db, workspace, "underXscore")
    backslash = _legacy_package(job_db, workspace, "back\\slash")
    _legacy_package(job_db, workspace, "backXslash")
    foreign = _legacy_package(job_db, other, "100% real")
    base = f"/api/workspaces/{workspace}/packages"

    assert _ids(client.get(base, params={"q": "100%"})) == [percent]
    assert _ids(client.get(base, params={"q": "under_"})) == [underscore]
    assert _ids(client.get(base, params={"q": "back\\"})) == [backslash]
    assert _ids(client.get(base, params={"q": f"#{percent}"})) == [percent]
    assert _ids(client.get(base, params={"q": f"#{foreign}"})) == []
    assert _ids(client.get(base, params={"q": "#0"})) == []
    assert percent_decoy != percent and underscore_decoy != underscore


def test_list_id_parser_bounds_conversion_and_leading_zeroes(client) -> None:
    workspace = "identity-api-id-overflow"
    other = "identity-api-id-overflow-other"
    _workspace(client, workspace)
    _workspace(client, other)
    job_db = client.app.state.job_db
    package_id = _legacy_package(job_db, workspace, "Boundary")
    foreign = _legacy_package(job_db, other, "Foreign")
    max_id = (1 << 63) - 1
    with job_db.write() as conn:
        conn.execute(
            "insert into workspace_packages(id, workspace_id, path, name)"
            " values (%s, %s, '', 'Max boundary')",
            (max_id, workspace),
        )
    client.raise_server_exceptions = False
    base = f"/api/workspaces/{workspace}/packages"

    oversized = client.get(base, params={"q": "#" + "9" * 4301})
    assert oversized.status_code == 200, oversized.text
    assert oversized.json() == {"packages": [], "next_cursor": None}
    assert _ids(client.get(base, params={"q": f"#{1 << 63}"})) == []
    assert _ids(client.get(base, params={"q": f"#{max_id}"})) == [max_id]
    assert _ids(client.get(base, params={"q": f"#000{package_id}"})) == [package_id]
    assert _ids(client.get(base, params={"q": "#" + "0" * 4300 + str(package_id)})) == [package_id]
    assert _ids(client.get(base, params={"q": f"#000{foreign}"})) == []

    document = '{"q":"","created_at":"2026-01-02T03:04:05+00:00","id":' + "9" * 4301 + "}"
    malformed = base64.urlsafe_b64encode(document.encode()).decode()
    assert client.get(base, params={"cursor": malformed}).status_code == 400


def test_list_keyset_tie_breaker_and_cursor_query_binding(client) -> None:
    workspace = "identity-api-keyset"
    _workspace(client, workspace)
    job_db = client.app.state.job_db
    package_ids = [
        _legacy_package(
            job_db,
            workspace,
            f"tie-{index}",
            created_at="2026-01-02T03:04:05.123456+00:00",
        )
        for index in range(5)
    ]
    expected = sorted(package_ids, reverse=True)
    base = f"/api/workspaces/{workspace}/packages"

    query_source = inspect.getsource(
        WorkspacePackageHistoryQueriesMixin.list_workspace_package_history
    )
    assert "order by created_at desc, id desc" in query_source
    assert "(created_at<%s or (created_at=%s and id<%s))" in query_source

    first = client.get(base, params={"q": "tie", "limit": 2})
    assert _ids(first) == expected[:2]
    cursor = first.json()["next_cursor"]
    assert isinstance(cursor, str) and cursor
    second = client.get(base, params={"q": "tie", "limit": 2, "cursor": cursor})
    assert _ids(second) == expected[2:4]
    third = client.get(
        base,
        params={"q": "tie", "limit": 2, "cursor": second.json()["next_cursor"]},
    )
    assert _ids(third) == expected[4:]
    assert third.json()["next_cursor"] is None
    assert (
        client.get(base, params={"q": "changed", "limit": 2, "cursor": cursor}).status_code == 400
    )
    assert client.get(base, params={"cursor": cursor}).status_code == 400
    assert client.get(base, params={"cursor": "malformed"}).status_code == 400
    oversized = base64.urlsafe_b64encode(
        json.dumps({"q": "", "created_at": "2026-01-02T03:04:05+00:00", "id": 1 << 63}).encode()
    ).decode()
    assert client.get(base, params={"cursor": oversized}).status_code == 400
    assert client.get(base, params={"q": "bad\x00query"}).status_code == 400
    assert client.get(base, params={"limit": 0}).status_code == 422
    assert client.get(base, params={"limit": 101}).status_code == 422


def test_viewer_reads_editor_writes_and_nonmember_gets_404(client) -> None:
    workspace = "identity-api-auth"
    _workspace(client, workspace)
    job = _ready_job(client, workspace)
    created = _create(client, workspace, str(job["id"]), name="Authorized")
    package_id = created.json()["package_id"]
    viewer, _ = create_user(client, "identity-viewer", {workspace: "viewer"})
    editor, _ = create_user(client, "identity-editor", {workspace: "editor"})
    outsider, _ = create_user(client, "identity-outsider", {})
    list_url = f"/api/workspaces/{workspace}/packages"
    detail_url = f"/api/workspaces/{workspace}/packages/{package_id}"

    listed = viewer.get(list_url, params={"q": f"#{package_id}"})
    assert listed.status_code == 200, listed.text
    assert listed.json()["packages"][0]["id"] == package_id
    assert viewer.get(detail_url).status_code == 200
    assert viewer.patch(detail_url, json={"name": "Viewer"}).status_code == 403
    assert outsider.get(list_url).status_code == 404
    assert outsider.get(detail_url).status_code == 404
    assert outsider.patch(detail_url, json={"name": "Outsider"}).status_code == 404
    edited = editor.patch(detail_url, json={"name": "Editor"})
    assert edited.status_code == 200, edited.text
    assert edited.json()["name"] == "Editor"
