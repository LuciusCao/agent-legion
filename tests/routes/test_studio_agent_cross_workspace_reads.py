"""Cross-workspace studio-agent discovery and explicit-target reads (#1569)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from server.app.auth import scoped_tokens
from server.app.routes.studio_agent_cross_workspace_contracts import (
    StudioAgentAccessibleWorkspace,
)
from server.app.services.node_code_seeding import seed_workspace_node_code
from server.app.services.node_codes import NodeCodeService
from server.app.services.workflow_revisions import WorkflowRevisionService
from tests.helpers import load_builtin_definition
from tests.helpers.seed import insert_job

HOME = "cross-home"
TARGET = "cross-target"
OTHER = "cross-other"
MISSING = "cross-missing"
NODE = "intake_knowledge_points"


def _scoped(client, job_db, user_id: str, *, home: str | None = HOME):
    token = scoped_tokens.mint_scoped_token(job_db, user_id, workspace_id=home)
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    return scoped


def _user(job_db, username: str, *, role: str = "member") -> str:
    return str(job_db.create_user(username, password_hash=None, role=role)["id"])


def _target_url(workspace_id: str, tail: str) -> str:
    return f"/api/studio-agent/tools/target-workspaces/{workspace_id}/{tail}"


@pytest.fixture
def workspaces(client, job_db) -> None:
    for workspace_id, name in (
        (HOME, "Cross Home"),
        (TARGET, "Cross Target"),
        (OTHER, "Cross Other"),
    ):
        job_db.create_workspace(name, workspace_id=workspace_id)
    definition = replace(load_builtin_definition("education_video_problems_generation"), key=TARGET)
    WorkflowRevisionService(job_db).ensure_active_revision(TARGET, definition)
    settings = client.app.state.settings
    code_service = NodeCodeService(
        job_db,
        custom_nodes_enabled=settings.executor_runtime.workflows.custom_nodes_enabled,
        max_code_bytes=settings.executor_runtime.workflows.node_code_max_bytes,
    )
    seed_workspace_node_code(
        code_service,
        TARGET,
        TARGET,
        NODE,
        (settings.root_dir / "workflow_nodes/example_intake.py").read_text(encoding="utf-8"),
        "cross-workspace test seed",
    )


def _seed_job(
    job_db,
    workspace_id: str,
    job_id: str,
    *,
    status: str = "failed",
    node_status: str = "failed",
) -> None:
    with job_db.connect() as conn:
        insert_job(conn, job_id=job_id, workspace_id=workspace_id, workflow_key=TARGET)
        conn.execute("update jobs set status=%s where id=%s", (status, job_id))
        conn.execute(
            "insert into job_nodes(job_id, node_key, status, error_message)"
            " values (%s, %s, %s, %s)",
            (job_id, NODE, node_status, "boom" if node_status == "failed" else ""),
        )


def _seed_run(job_db, job_id: str, log_path: str) -> int:
    with job_db.connect() as conn:
        row = conn.execute(
            "insert into node_runs(job_id, node_key, status, error_message, log_path)"
            " values (%s, %s, 'failed', 'boom', %s) returning id",
            (job_id, NODE, log_path),
        ).fetchone()
    return int(row["id"])


def _seed_read_data(job_db, settings) -> int:
    _seed_job(job_db, TARGET, "job-a")
    _seed_job(job_db, TARGET, "job-b", status="completed", node_status="completed")
    _seed_job(job_db, OTHER, "job-c", status="completed", node_status="completed")
    job_dir = settings.jobs_dir / "job-a"
    job_dir.mkdir(parents=True, exist_ok=True)
    secret = "cross-workspace-log-secret"
    settings.config["test_secret"] = secret
    log_path = "jobs/job-a/run-1.log"
    (job_dir / "run-1.log").write_text(
        f"{settings.root_dir.resolve()}\n{secret}\nError: boom\n", encoding="utf-8"
    )
    (job_dir / "report.json").write_text('{"ok": true}', encoding="utf-8")
    return _seed_run(job_db, "job-a", log_path)


def _assert_no_sensitive_metadata(value) -> None:
    forbidden = {
        "log_path",
        "run_dir",
        "storage_key",
        "signed_url",
        "raw_url",
        "input_json",
        "config_json",
        "workflow_definition_snapshot_json",
    }
    if isinstance(value, dict):
        for key, item in value.items():
            assert str(key) not in forbidden
            assert "secret" not in str(key).lower()
            _assert_no_sensitive_metadata(item)
    elif isinstance(value, list):
        for item in value:
            _assert_no_sensitive_metadata(item)


def test_accessible_workspaces_uses_one_batch_role_query_and_hides_non_members(
    client, job_db, workspaces, monkeypatch
) -> None:
    del workspaces
    user_id = _user(job_db, "cross-discovery")
    job_db.upsert_workspace_member(HOME, user_id, "viewer")
    job_db.upsert_workspace_member(TARGET, user_id, "editor")
    scoped = _scoped(client, job_db, user_id)
    calls = []
    app_db = client.app.state.job_db
    original = app_db.list_studio_agent_workspace_roles

    def counted(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    def no_per_workspace_role_lookup(*args, **kwargs):
        raise AssertionError("N+1 role lookup")

    monkeypatch.setattr(app_db, "list_studio_agent_workspace_roles", counted)
    monkeypatch.setattr(app_db, "get_workspace_role", no_per_workspace_role_lookup)

    response = scoped.get("/api/studio-agent/tools/accessible-workspaces")

    assert response.status_code == 200, response.text
    assert response.json() == {
        "home_workspace_id": HOME,
        "workspaces": [
            {"id": HOME, "name": "Cross Home", "effective_role": "viewer"},
            {"id": TARGET, "name": "Cross Target", "effective_role": "editor"},
        ],
    }
    assert len(calls) == 1


def test_accessible_workspaces_admin_projection_includes_all_as_admin(
    client, job_db, workspaces
) -> None:
    del workspaces
    user_id = _user(job_db, "cross-discovery-admin", role="admin")
    scoped = _scoped(client, job_db, user_id)

    response = scoped.get("/api/studio-agent/tools/accessible-workspaces")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["home_workspace_id"] == HOME
    assert {row["id"]: row["effective_role"] for row in body["workspaces"]} == {
        HOME: "admin",
        TARGET: "admin",
        OTHER: "admin",
    }


def test_accessible_workspace_dto_rejects_unlisted_fields() -> None:
    with pytest.raises(ValueError):
        StudioAgentAccessibleWorkspace(
            id="ws", name="Workspace", effective_role="viewer", storage_key="private"
        )


@pytest.mark.parametrize("role", ["viewer", "editor", "admin"])
def test_target_reads_follow_current_effective_role(client, job_db, workspaces, role) -> None:
    del workspaces
    user_id = _user(job_db, f"cross-role-{role}", role="admin" if role == "admin" else "member")
    if role != "admin":
        job_db.upsert_workspace_member(HOME, user_id, "viewer")
        job_db.upsert_workspace_member(TARGET, user_id, role)
    scoped = _scoped(client, job_db, user_id)

    assert scoped.get(_target_url(TARGET, "workflow/active")).status_code == 200
    assert scoped.get(_target_url(TARGET, "jobs")).status_code == 200


def test_non_member_and_unknown_target_have_identical_404(client, job_db, workspaces) -> None:
    del workspaces
    user_id = _user(job_db, "cross-outsider")
    scoped = _scoped(client, job_db, user_id)

    foreign = scoped.get(_target_url(TARGET, "workflow/active"))
    unknown = scoped.get(_target_url(MISSING, "workflow/active"))

    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json() == unknown.json() == {"detail": "Workspace not found"}


def test_admin_unknown_target_is_also_404(client, job_db, workspaces) -> None:
    del workspaces
    user_id = _user(job_db, "cross-admin-unknown", role="admin")
    scoped = _scoped(client, job_db, user_id)
    assert scoped.get(_target_url(MISSING, "jobs")).status_code == 404


def test_target_membership_revocation_and_downgrade_take_effect_immediately(
    client, job_db, workspaces, monkeypatch
) -> None:
    del workspaces
    user_id = _user(job_db, "cross-revoked")
    job_db.upsert_workspace_member(HOME, user_id, "viewer")
    job_db.upsert_workspace_member(TARGET, user_id, "editor")
    scoped = _scoped(client, job_db, user_id)
    from server.app.routes import studio_agent_cross_workspace_tools as cross_tools

    role_calls = []
    original = cross_tools.current_workspace_role

    def counted_role(job_db, workspace_id, user):
        role_calls.append(workspace_id)
        return original(job_db, workspace_id, user)

    monkeypatch.setattr(cross_tools, "current_workspace_role", counted_role)
    url = _target_url(TARGET, "workflow/active")
    assert scoped.get(url).status_code == 200

    job_db.upsert_workspace_member(TARGET, user_id, "viewer")
    assert scoped.get(url).status_code == 200

    job_db.delete_workspace_member(TARGET, user_id)
    assert scoped.get(url).status_code == 404
    listed = scoped.get("/api/studio-agent/tools/accessible-workspaces").json()
    assert [row["id"] for row in listed["workspaces"]] == [HOME]
    assert role_calls == [TARGET, TARGET, TARGET]


def test_admin_demotion_rechecks_target_membership(client, job_db, workspaces) -> None:
    del workspaces
    user_id = _user(job_db, "cross-demoted-admin", role="admin")
    scoped = _scoped(client, job_db, user_id)
    url = _target_url(TARGET, "jobs")
    assert scoped.get(url).status_code == 200

    job_db.update_user(user_id, role="member")
    assert scoped.get(url).status_code == 404

    job_db.upsert_workspace_member(TARGET, user_id, "viewer")
    assert scoped.get(url).status_code == 200
    listed = scoped.get("/api/studio-agent/tools/accessible-workspaces").json()
    roles = {row["id"]: row["effective_role"] for row in listed["workspaces"]}
    assert roles == {TARGET: "viewer"}


def test_disabled_user_cannot_use_previously_minted_scoped_token(
    client, job_db, workspaces
) -> None:
    del workspaces
    user_id = _user(job_db, "cross-disabled")
    job_db.upsert_workspace_member(TARGET, user_id, "viewer")
    scoped = _scoped(client, job_db, user_id)
    job_db.update_user(user_id, disabled=True)
    assert scoped.get(_target_url(TARGET, "jobs")).status_code == 401


def test_anonymous_full_session_and_machine_token_cannot_use_scoped_only_surface(
    client, job_db, workspaces, anon_client
) -> None:
    del workspaces
    _token_id, api_token = client.app.state.workspace_api_token_store.issue_api_token(
        workspace_id=TARGET, label="cross-workspace-test"
    )
    machine = client.__class__(client.app)
    machine.headers["authorization"] = f"Bearer {api_token}"
    urls = [
        "/api/studio-agent/tools/accessible-workspaces",
        _target_url(TARGET, "workflow/active"),
    ]
    for url in urls:
        assert anon_client.get(url).status_code == 401
        full = client.get(url)
        assert full.status_code == 403
        assert "scoped token" in full.json()["detail"]
        machine_response = machine.get(url)
        assert machine_response.status_code == 403
        assert "scoped token" in machine_response.json()["detail"]


def test_bound_home_token_can_read_member_target_but_legacy_home_guard_is_unchanged(
    client, job_db, workspaces
) -> None:
    del workspaces
    user_id = _user(job_db, "cross-bound-home")
    job_db.upsert_workspace_member(HOME, user_id, "viewer")
    job_db.upsert_workspace_member(TARGET, user_id, "viewer")
    scoped = _scoped(client, job_db, user_id, home=HOME)

    assert scoped.get(_target_url(TARGET, "workflow/active")).status_code == 200
    legacy = scoped.get(f"/api/studio-agent/tools/workspaces/{TARGET}/workflow/active")
    assert legacy.status_code == 403
    assert "bound" in legacy.json()["detail"]


def test_explicit_target_read_surface_is_trimmed_and_sanitized(client, job_db, workspaces) -> None:
    del workspaces
    settings = client.app.state.settings
    run_id = _seed_read_data(job_db, settings)
    user_id = _user(job_db, "cross-read-surface")
    job_db.upsert_workspace_member(TARGET, user_id, "viewer")
    scoped = _scoped(client, job_db, user_id)

    active = scoped.get(_target_url(TARGET, "workflow/active"))
    assert active.status_code == 200, active.text
    assert active.json()["state"] == "active"
    assert active.json()["workflow_key"] == TARGET

    code = scoped.get(_target_url(TARGET, f"nodes/{NODE}/code"))
    assert code.status_code == 200, code.text
    assert code.json()["origin"] in {"builtin", "custom"}
    assert code.json()["code"]

    listed = scoped.get(_target_url(TARGET, "jobs"))
    assert listed.status_code == 200, listed.text
    assert {row["id"] for row in listed.json()["jobs"]} == {"job-a", "job-b"}
    _assert_no_sensitive_metadata(listed.json())

    detail = scoped.get(_target_url(TARGET, "jobs/job-a"))
    assert detail.status_code == 200, detail.text
    assert detail.json()["job"]["id"] == "job-a"
    assert "suggested_actions" not in detail.json()
    assert set(detail.json()) == {"job", "nodes", "runs", "artifacts"}
    _assert_no_sensitive_metadata(detail.json())

    logs = scoped.get(_target_url(TARGET, "jobs/job-a/logs"))
    assert logs.status_code == 200, logs.text
    assert logs.json()["run_id"] == run_id
    assert "Error: boom" in logs.json()["log"]
    assert str(settings.root_dir.resolve()) not in logs.text
    assert "cross-workspace-log-secret" not in logs.text
    _assert_no_sensitive_metadata(logs.json())

    artifact = scoped.get(_target_url(TARGET, "jobs/job-a/artifacts/report.json"))
    assert artifact.status_code == 200, artifact.text
    assert artifact.json() == {"name": "report.json", "content": '{"ok": true}', "truncated": False}
    _assert_no_sensitive_metadata(artifact.json())

    compared = scoped.get(
        _target_url(TARGET, "jobs/compare"), params={"job_id_a": "job-a", "job_id_b": "job-b"}
    )
    assert compared.status_code == 200, compared.text
    assert compared.json()["summary"]["newly_failed"] == [NODE]
    _assert_no_sensitive_metadata(compared.json())


def test_mcp_tools_call_the_real_cross_workspace_api(
    client, job_db, workspaces, monkeypatch
) -> None:
    del workspaces
    _seed_read_data(job_db, client.app.state.settings)
    user_id = _user(job_db, "cross-real-mcp")
    job_db.upsert_workspace_member(HOME, user_id, "viewer")
    job_db.upsert_workspace_member(TARGET, user_id, "viewer")
    token = scoped_tokens.mint_scoped_token(job_db, user_id, workspace_id=HOME)
    from server.app.mcp_server.config import McpServerConfig
    from server.app.mcp_server.server import create_mcp_server

    api_base = "http://cross-workspace.test"
    config = McpServerConfig(api_base=api_base, token=token)

    class LoopbackClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, method, url, json=None, headers=None):
            response = client.request(
                method, url.removeprefix(api_base), json=json, headers=headers
            )
            return SimpleNamespace(status_code=response.status_code, text=response.text)

    monkeypatch.setattr("server.app.mcp_server.tool_client.httpx.AsyncClient", LoopbackClient)
    server = create_mcp_server(config)

    def call(name: str, args: dict) -> dict:
        blocks = asyncio.run(server.call_tool(name, args))
        text = "".join(block.text for block in blocks if block.type == "text")
        return json.loads(text)

    discovery = call("list_accessible_workspaces", {})
    assert {row["id"] for row in discovery["workspaces"]} == {HOME, TARGET}
    detail = call("get_target_job_detail", {"target_workspace_id": TARGET, "job_id": "job-a"})
    assert detail["job"]["id"] == "job-a"
    assert "suggested_actions" not in detail


def test_target_path_with_foreign_job_idor_is_indistinguishable_from_unknown(
    client, job_db, workspaces
) -> None:
    del workspaces
    _seed_read_data(job_db, client.app.state.settings)
    user_id = _user(job_db, "cross-idor")
    job_db.upsert_workspace_member(TARGET, user_id, "viewer")
    scoped = _scoped(client, job_db, user_id)

    for tail in ("jobs/job-c", "jobs/job-c/logs", "jobs/job-c/artifacts/report.json"):
        foreign = scoped.get(_target_url(TARGET, tail))
        missing = scoped.get(_target_url(TARGET, tail.replace("job-c", "job-missing")))
        assert foreign.status_code == missing.status_code == 404, tail
        assert foreign.json() == missing.json(), tail

    foreign_compare = scoped.get(
        _target_url(TARGET, "jobs/compare"), params={"job_id_a": "job-a", "job_id_b": "job-c"}
    )
    missing_compare = scoped.get(
        _target_url(TARGET, "jobs/compare"),
        params={"job_id_a": "job-a", "job_id_b": "job-missing"},
    )
    assert foreign_compare.status_code == missing_compare.status_code == 404
    assert foreign_compare.json() == missing_compare.json()


def test_denied_targets_never_construct_the_read_service(
    client, job_db, workspaces, monkeypatch
) -> None:
    del workspaces
    user_id = _user(job_db, "cross-zero-effects")
    scoped = _scoped(client, job_db, user_id)

    class NoReadService:
        def __init__(self, *args, **kwargs):
            raise AssertionError("denied request reached the read service")

    monkeypatch.setattr(
        "server.app.routes.studio_agent_cross_workspace_tools.StudioAgentCrossWorkspaceReads",
        NoReadService,
    )
    tails = (
        "workflow/active",
        f"nodes/{NODE}/code",
        "jobs",
        "jobs/compare?job_id_a=job-a&job_id_b=job-b",
        "jobs/job-a",
        "jobs/job-a/logs",
        "jobs/job-a/artifacts/report.json",
    )
    for tail in tails:
        response = scoped.get(_target_url(TARGET, tail))
        assert response.status_code == 404, tail
        assert response.json() == {"detail": "Workspace not found"}


def test_target_route_inventory_is_get_only_and_uses_the_explicit_target_guard(
    client,
) -> None:
    target_routes = [
        route for route in client.app.routes if "target-workspaces" in getattr(route, "path", "")
    ]
    assert len(target_routes) == 7
    for route in target_routes:
        assert route.methods == {"GET"}
        names = []
        stack = [route.dependant]
        while stack:
            node = stack.pop()
            if node.call is not None:
                names.append(getattr(node.call, "__name__", str(node.call)))
            stack.extend(node.dependencies)
        assert "require_studio_agent_target_workspace" in names
        assert "require_studio_agent_scope" in names
        assert "require_workspace_access" not in names

    paths = client.app.openapi()["paths"]
    for path, operations in paths.items():
        if "target-workspaces" in path:
            assert set(operations) == {"get"}
    detail_schema = client.app.openapi()["components"]["schemas"]["StudioAgentTargetJobDetail"]
    assert set(detail_schema["properties"]) == {"job", "nodes", "runs", "artifacts"}
    # Legacy home authoring routes stay registered on their original paths.
    assert "put" in paths["/api/studio-agent/tools/workspaces/{workspace_id}/workflow/draft"]
    assert (
        "post"
        in paths["/api/studio-agent/tools/workspaces/{workspace_id}/skills/{skill_key}/versions"]
    )
