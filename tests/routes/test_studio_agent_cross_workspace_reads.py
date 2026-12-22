"""Cross-workspace studio-agent discovery and explicit-target reads (#1569)."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import quote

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


def _publish_secret_workflow(job_db) -> None:
    from server.app.services.workflow_draft_publish import publish_workflow_draft

    definition_yaml = f"""
key: {TARGET}
label: Public Target
nodes:
  {NODE}:
    type: code
    capability: {NODE}
    config_schema:
      type: object
      properties:
        api_key:
          type: string
          secret: true
        kept:
          type: string
        connection:
          type: string
        credential:
          type: string
          secret_ref: true
    config:
      kept: visible
      connection: cms-main
      credential: vault:cms-api-key
      timeout_seconds: 120
      api_key: {{secret_ref: "node:{TARGET}:{NODE}:api_key"}}
    outputs: [knowledge_point.json]
"""
    ok, errors = publish_workflow_draft(job_db, TARGET, definition_yaml)
    assert (ok, errors) == (True, [])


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
    (job_dir / "reports").mkdir(exist_ok=True)
    (job_dir / "reports" / "final.json").write_text('{"nested": true}', encoding="utf-8")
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


def test_target_active_workflow_includes_definition_and_masks_private_references(
    client, job_db, workspaces
) -> None:
    del workspaces
    _publish_secret_workflow(job_db)
    user_id = _user(job_db, "cross-secret-workflow")
    job_db.upsert_workspace_member(TARGET, user_id, "viewer")
    scoped = _scoped(client, job_db, user_id)

    response = scoped.get(_target_url(TARGET, "workflow/active"))

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"state", "revision", "workflow", "definition_yaml"}
    assert body["state"] == "active"
    assert body["revision"]["workspace_id"] == TARGET
    assert body["workflow"]["key"] == TARGET
    assert "workflow_key" not in body
    public_node = next(node for node in body["workflow"]["nodes"] if node["key"] == NODE)
    assert public_node["label"] == NODE
    assert public_node["config"] == {
        "kept": "visible",
        "connection": "cms-main",
        "credential": {"secret_set": True},
        "timeout_seconds": 120,
        "api_key": {"secret_set": True},
    }
    assert public_node["config_schema"]["properties"]["api_key"] == {
        "type": "string",
        "secret": True,
    }
    import yaml

    raw_node = yaml.safe_load(body["definition_yaml"])["nodes"][NODE]
    assert raw_node["config"] == public_node["config"]
    assert raw_node["config_schema"] == public_node["config_schema"]
    assert f"node:{TARGET}:{NODE}:api_key" not in response.text
    assert "vault:cms-api-key" not in response.text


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
    assert active.json()["revision"]["workspace_id"] == TARGET
    assert active.json()["workflow"]["key"] == TARGET
    assert f"key: {TARGET}" in active.json()["definition_yaml"]
    assert "workflow_key" not in active.json()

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

    nested = scoped.get(_target_url(TARGET, "jobs/job-a/artifacts/reports/final.json"))
    assert nested.status_code == 200, nested.text
    assert nested.json() == {
        "name": "reports/final.json",
        "content": '{"nested": true}',
        "truncated": False,
    }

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
    _publish_secret_workflow(job_db)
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

    def call_text(name: str, args: dict) -> str:
        blocks = asyncio.run(server.call_tool(name, args))
        return "".join(block.text for block in blocks if block.type == "text")

    def call(name: str, args: dict) -> dict:
        return json.loads(call_text(name, args))

    discovery = call("list_accessible_workspaces", {})
    assert {row["id"] for row in discovery["workspaces"]} == {HOME, TARGET}
    active_text = call_text("get_target_active_workflow", {"target_workspace_id": TARGET})
    active = json.loads(active_text)
    assert active["state"] == "active"
    assert active["revision"]["workspace_id"] == TARGET
    assert f"key: {TARGET}" in active["definition_yaml"]
    assert "workflow_key" not in active
    active_node = next(node for node in active["workflow"]["nodes"] if node["key"] == NODE)
    assert active_node["config"]["connection"] == "cms-main"
    assert active_node["config"]["timeout_seconds"] == 120
    assert active_node["config"]["credential"] == {"secret_set": True}
    assert active_node["config"]["api_key"] == {"secret_set": True}
    assert active_node["config_schema"]["properties"]["api_key"]["secret"] is True
    assert f"node:{TARGET}:{NODE}:api_key" not in active_text
    assert "vault:cms-api-key" not in active_text
    detail = call("get_target_job_detail", {"target_workspace_id": TARGET, "job_id": "job-a"})
    assert detail["job"]["id"] == "job-a"
    assert "suggested_actions" not in detail
    nested = call(
        "read_target_artifact",
        {"target_workspace_id": TARGET, "job_id": "job-a", "artifact_name": "reports/final.json"},
    )
    assert nested == {
        "name": "reports/final.json",
        "content": '{"nested": true}',
        "truncated": False,
    }

    bad_id = "bad\x00id"
    malformed_calls = [
        ("get_target_active_workflow", {"target_workspace_id": bad_id}),
        ("list_target_jobs", {"target_workspace_id": bad_id}),
        ("get_target_node_code", {"target_workspace_id": TARGET, "node_key": bad_id}),
        ("get_target_job_detail", {"target_workspace_id": TARGET, "job_id": bad_id}),
        ("get_target_node_logs", {"target_workspace_id": TARGET, "job_id": bad_id}),
        (
            "read_target_artifact",
            {"target_workspace_id": TARGET, "job_id": bad_id, "artifact_name": "report.json"},
        ),
        (
            "compare_target_jobs",
            {"target_workspace_id": TARGET, "job_id_a": bad_id, "job_id_b": "job-b"},
        ),
        (
            "compare_target_jobs",
            {"target_workspace_id": TARGET, "job_id_a": "job-a", "job_id_b": bad_id},
        ),
    ]
    for name, args in malformed_calls:
        text = call_text(name, args)
        assert text.startswith("HTTP 404: "), (name, args, text)
        assert "DataError" not in text
        assert "500" not in text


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
        f"skills/{TARGET}/missing",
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


def test_control_character_ids_fail_before_workspace_query_and_read_delegates(
    client, job_db, workspaces, monkeypatch, caplog
) -> None:
    del workspaces
    user_id = _user(job_db, "cross-control-ids")
    job_db.upsert_workspace_member(TARGET, user_id, "viewer")
    scoped = _scoped(client, job_db, user_id)
    caplog.set_level(logging.WARNING)
    caplog.clear()

    app_db = client.app.state.job_db
    with monkeypatch.context() as workspace_guard:

        def no_workspace_query(*args, **kwargs):
            raise AssertionError("malformed workspace reached the database")

        workspace_guard.setattr(app_db, "get_workspace", no_workspace_query)
        for control in ("\x00", "\n", "\x1f", "\x7f"):
            bad_target = quote(f"bad{control}target", safe="")
            for tail in ("workflow/active", f"skills/{TARGET}/read", "jobs"):
                response = scoped.get(_target_url(bad_target, tail))
                assert response.status_code == 404, (control, tail, response.text)
                assert response.json() == {"detail": "Workspace not found"}

    from server.app.services.studio_agent_job_tools import StudioAgentJobToolsService
    from server.app.services.studio_agent_tools import StudioAgentToolsService

    def no_delegate(*args, **kwargs):
        raise AssertionError("malformed resource id reached a read delegate")

    monkeypatch.setattr(StudioAgentToolsService, "get_node_code_state", no_delegate)
    for method in ("get_job_detail", "get_node_logs", "read_artifact", "compare_jobs"):
        monkeypatch.setattr(StudioAgentJobToolsService, method, no_delegate)

    bad_id = "bad\x00id"
    bad_segment = quote(bad_id, safe="")
    for tail in (
        f"nodes/{bad_segment}/code",
        f"jobs/{bad_segment}",
        f"jobs/{bad_segment}/logs",
        f"jobs/{bad_segment}/artifacts/report.json",
    ):
        response = scoped.get(_target_url(TARGET, tail))
        assert response.status_code == 404, (tail, response.text)
        expected = "Workflow node not found" if tail.startswith("nodes/") else "Job not found"
        assert response.json() == {"detail": expected}

    bad_log_node = scoped.get(_target_url(TARGET, "jobs/job-a/logs"), params={"node_key": bad_id})
    assert bad_log_node.status_code == 404
    assert bad_log_node.json() == {"detail": "Workflow node not found"}

    for first, second in ((bad_id, "job-b"), ("job-a", bad_id)):
        response = scoped.get(
            _target_url(TARGET, "jobs/compare"),
            params={"job_id_a": first, "job_id_b": second},
        )
        assert response.status_code == 404, (first, second, response.text)
        assert response.json() == {"detail": "Job not found"}

    assert "DataError" not in caplog.text
    assert "psycopg" not in caplog.text
    assert "Traceback" not in caplog.text


def test_artifact_name_control_character_keeps_existing_400(client, job_db, workspaces) -> None:
    del workspaces
    _seed_job(job_db, TARGET, "job-a")
    user_id = _user(job_db, "cross-artifact-control")
    job_db.upsert_workspace_member(TARGET, user_id, "viewer")
    scoped = _scoped(client, job_db, user_id)
    artifact_name = quote("report.json\x00", safe="")

    response = scoped.get(_target_url(TARGET, f"jobs/job-a/artifacts/{artifact_name}"))

    assert response.status_code == 400, response.text


def test_nested_artifact_path_keeps_traversal_whitelist_and_missing_404(
    client, job_db, workspaces
) -> None:
    del workspaces
    _seed_read_data(job_db, client.app.state.settings)
    user_id = _user(job_db, "cross-nested-artifact-guard")
    job_db.upsert_workspace_member(TARGET, user_id, "viewer")
    scoped = _scoped(client, job_db, user_id)

    for artifact_name, encoded_name in (
        ("../secret.json", quote("../secret.json", safe="")),
        ("/etc/passwd", quote("/etc/passwd", safe="")),
        ("..\\secret.json", quote("..\\secret.json", safe="")),
        ("reports/../secret.json", quote("reports/../secret.json", safe="")),
        ("reports/%2e%2e/secret.json", "reports/%2e%2e/secret.json"),
    ):
        response = scoped.get(_target_url(TARGET, f"jobs/job-a/artifacts/{encoded_name}"))
        assert response.status_code == 400, (artifact_name, response.text)
        assert "nested" not in response.text

    double_encoded = quote(quote("../secret.json", safe=""), safe="")
    response = scoped.get(_target_url(TARGET, f"jobs/job-a/artifacts/{double_encoded}"))
    assert response.status_code == 400, response.text

    missing = scoped.get(_target_url(TARGET, "jobs/job-a/artifacts/reports/missing.json"))
    assert missing.status_code == 404, missing.text


def test_external_id_shape_gate_does_not_narrow_legal_historical_ids() -> None:
    from server.app.services import job_artifact_names
    from server.app.services.studio_agent_cross_workspace_reads import (
        has_control_characters,
    )

    for value in ("legacy workspace 中文", "node:with spaces/🙂", "job_历史:source"):
        assert not has_control_characters(value)
        assert job_artifact_names.is_plausible_job_id(value)


def test_target_route_inventory_scopes_reads_and_pending_request(client) -> None:
    prefix = "/api/studio-agent/tools/target-workspaces/"
    expected_get_paths = {
        "workflow/active",
        "workflow/draft",
        "skills-shared",
        "skills/{skill_key:path}",
        "nodes/{node_key}/code",
        "jobs",
        "jobs/compare",
        "jobs/{job_id}",
        "jobs/{job_id}/logs",
        "jobs/{job_id}/artifacts/{artifact_name:path}",
        "jobs/{job_id}/input-sources",
        "release-manifest",
        "release-manifest/revisions",
        "packages",
        "packages/{package_id:int}",
        "packages/{package_id:int}/jobs",
        "packages/{package_id:int}/items",
        "runs/{run_id}/items",
        "action-requests/{request_id}",
    }
    target_routes = [
        route for route in client.app.routes if getattr(route, "path", "").startswith(prefix)
    ]
    assert len(target_routes) == 20
    assert {
        route.path.removeprefix(prefix).removeprefix("{target_workspace_id}/")
        for route in target_routes
        if route.methods == {"GET"}
    } == expected_get_paths
    assert [route.path for route in target_routes if route.methods == {"POST"}] == [
        f"{prefix}{{target_workspace_id}}/action-requests"
    ]
    for route in target_routes:
        names = []
        stack = [route.dependant]
        while stack:
            node = stack.pop()
            if node.call is not None:
                names.append(getattr(node.call, "__name__", str(node.call)))
            stack.extend(node.dependencies)
        if route.methods == {"POST"}:
            assert route.path.endswith("/action-requests")
            assert "require_studio_agent_target_editor" in names
        else:
            assert route.methods == {"GET"}
            assert "require_studio_agent_target_workspace" in names
        assert "require_studio_agent_scope" in names
        assert "require_workspace_access" not in names

    paths = client.app.openapi()["paths"]
    for path, operations in paths.items():
        if "target-workspaces" in path:
            assert set(operations) == ({"post"} if path.endswith("/action-requests") else {"get"})
    detail_schema = client.app.openapi()["components"]["schemas"]["StudioAgentTargetJobDetail"]
    assert set(detail_schema["properties"]) == {"job", "nodes", "runs", "artifacts"}
    active_schema = client.app.openapi()["components"]["schemas"][
        "StudioAgentTargetActiveWorkflowResponse"
    ]
    assert set(active_schema["properties"]) == {
        "state",
        "revision",
        "workflow",
        "definition_yaml",
    }
    # Legacy home authoring routes stay registered on their original paths.
    assert "put" in paths["/api/studio-agent/tools/workspaces/{workspace_id}/workflow/draft"]
    assert (
        "post"
        in paths["/api/studio-agent/tools/workspaces/{workspace_id}/skills/{skill_key}/versions"]
    )
