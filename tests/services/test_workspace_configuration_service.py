import pytest

from server.app.executors.leases import ExecutorLeaseRepository
from server.app.executors.models import LeaseClaimRequest
from server.app.services.job_errors import InvalidOperationError, NotFoundError
from server.app.services.workspace_configuration import WorkspaceConfigurationService


@pytest.fixture
def workspace_service(job_db, settings):
    return WorkspaceConfigurationService(job_db, settings)


@pytest.fixture
def workspace(workspace_service):
    return workspace_service.create({"id": "education_video_problems_generation", "name": "Test"})


def test_workspace_configuration_missing_workspace_raises_domain_error(workspace_service):
    with pytest.raises(NotFoundError, match="Workspace not found"):
        workspace_service.get("missing")


def test_workspace_configuration_rejects_unknown_settings_section(workspace_service, workspace):
    with pytest.raises(NotFoundError, match="Unknown settings section"):
        workspace_service.update_section(workspace["id"], "unknown", {})


def test_replace_configuration_saves_workspace_and_node_limits_in_one_transaction(
    workspace_service: WorkspaceConfigurationService,
    workspace,
) -> None:
    # P-0.5：allocations/bindings 已随 executor 概念退役，只剩节点并发上限。
    result = workspace_service.replace_configuration(
        workspace["id"],
        workspace_patch={"name": "Reading"},
        settings_patch={},
        node_limits=[
            {
                "node_key": "publish_content",
                "concurrency_limit": 2,
            }
        ],
    )
    assert result["workspace"]["name"] == "Reading"
    assert "workflowKey" not in result["settings"]  # #211 M3: retired
    assert result["execution_configuration"]["node_limits"][0]["concurrency_limit"] == 2


def test_replace_configuration_rolls_back_workspace_on_invalid_node_limit(
    workspace_service: WorkspaceConfigurationService,
    workspace,
) -> None:
    original_name = workspace["name"]
    with pytest.raises(InvalidOperationError):
        workspace_service.replace_configuration(
            workspace["id"],
            workspace_patch={"name": "Must Roll Back"},
            settings_patch={},
            node_limits=[
                {
                    "node_key": "unknown_node",
                    "concurrency_limit": 1,
                }
            ],
        )
    persisted = workspace_service.get(workspace["id"])
    assert persisted["name"] == original_name
    assert workspace_service.job_db.get_workspace_node_limits(workspace["id"]) == []


def test_workspace_configuration_update_delegates(workspace_service, workspace):
    updated = workspace_service.update(workspace["id"], {"description": "New description"})
    assert updated["description"] == "New description"


def test_workspace_configuration_settings_payload(workspace_service, workspace):
    payload = workspace_service.settings_payload(workspace["id"])
    assert "workflowKey" not in payload  # #211 M3: retired settings member
    assert "entityType" not in payload  # #1613: retired workspace default entity
    assert payload["previewHidden"] == []


def _claim_code_lease(job_db, workspace_id: str, job_id: str, settings, capacity: int = 16):
    repo = ExecutorLeaseRepository(job_db, data_dir=job_db.jobs_dir.parent)
    claim = repo.try_claim(
        LeaseClaimRequest(
            executor_id="code",
            global_capacity=capacity,
            workspace_id=workspace_id,
            job_id=job_id,
            workflow_key="education_video_problems_generation",
            node_key="fetch",
            capability="fetch",
            local_node_limit=None,
            lease_ttl_seconds=60,
            log_path=str(settings.logs_dir / "run.log"),
        )
    )
    assert claim is not None
    return claim


def _code_job(job_db, workspace_id: str, source_id: str):
    return job_db.create_job(
        workflow_key="education_video_problems_generation",
        source_type="question",
        source_id=source_id,
        run_id="",
        title=f"Job {source_id}",
        node_keys=["fetch"],
        workspace_id=workspace_id,
    )


def test_code_pool_stats_report_capacity_and_leases(workspace_service, workspace, job_db, settings):
    job = _code_job(job_db, workspace["id"], "s1")
    _claim_code_lease(job_db, workspace["id"], job["id"], settings)

    stats = workspace_service.stats(workspace["id"])
    # P-0.5：单一隐含 code 池；容量来自实例设置，running 是本工作区在跑数，
    # available 是全局剩余。
    pool = stats["code_pool"]
    assert pool == {"capacity": 16, "running": 1, "available": 15}


def test_code_pool_stats_available_respects_global_usage_by_other_workspaces(
    workspace_service, workspace, job_db, settings
):
    other = workspace_service.create({"id": "other_ws", "name": "Other"})
    for i in range(16):
        job = _code_job(job_db, other["id"], f"global-{i}")
        _claim_code_lease(job_db, other["id"], job["id"], settings)

    stats = workspace_service.stats(workspace["id"])
    pool = stats["code_pool"]
    assert pool["running"] == 0
    assert pool["available"] == 0


def test_create_workspace_binds_key_and_seeds_nothing(workspace_service, job_db):
    """Schema v62: the id is bound as the workflow key; creation seeds no
    revision (demo provisioning is `make import-demo` / scripts/seed_demo.py)."""
    workspace = workspace_service.create({"id": "fresh_ws", "name": "WS"})
    assert workspace["id"] == "fresh_ws"
    assert job_db.get_active_workflow_revision(workspace["id"], "fresh_ws") is None


def _save(workspace_service, workspace_id: str, agent_capacity: int | None = None):
    return workspace_service.replace_configuration(
        workspace_id,
        workspace_patch={},
        settings_patch={},
        node_limits=[],
        agent_capacity=agent_capacity,
    )


def test_agent_capacity_defaults_to_unset(workspace_service, workspace):
    result = _save(workspace_service, workspace["id"])
    assert result["agent_capacity"] is None
    assert workspace_service.job_db.get_workspace_agent_capacity(workspace["id"]) is None


def test_replace_configuration_saves_agent_capacity_and_omission_leaves_it(
    workspace_service, workspace
):
    result = _save(workspace_service, workspace["id"], agent_capacity=6)
    assert result["agent_capacity"] == 6
    assert workspace_service.job_db.get_workspace_agent_capacity(workspace["id"]) == 6

    unchanged = _save(workspace_service, workspace["id"])
    assert unchanged["agent_capacity"] == 6


def test_replace_configuration_rejects_non_positive_agent_capacity(workspace_service, workspace):
    with pytest.raises(InvalidOperationError, match="Agent capacity"):
        _save(workspace_service, workspace["id"], agent_capacity=0)
    assert workspace_service.job_db.get_workspace_agent_capacity(workspace["id"]) is None


def test_update_workflow_rejects_key_change(workspace_service, job_db):
    """Schema v62: the workflow key is bound to the workspace id; changing it
    (even before any revision exists) is rejected."""
    workspace = workspace_service.create(
        {"id": "education_video_problems_generation", "name": "WS"}
    )
    with pytest.raises(InvalidOperationError, match="immutable"):
        workspace_service.update_section(workspace["id"], "workflow", {"workflowKey": "other_flow"})
    assert (
        job_db.get_active_workflow_revision(workspace["id"], "education_video_problems_generation")
        is None
    )


def test_update_workflow_accepts_unchanged_key(workspace_service, job_db):
    """Legacy clients that resend the bound key (no-op) keep working: the
    section answers 200 with the unchanged workspace instead of 400."""
    workspace = workspace_service.create(
        {"id": "education_video_problems_generation", "name": "WS"}
    )
    result = workspace_service.update_section(
        workspace["id"], "workflow", {"workflowKey": "education_video_problems_generation"}
    )
    # #211 M3: the settings payload no longer echoes a separate key.
    assert "workflowKey" not in result
    stored = job_db.get_workspace(workspace["id"])
    assert stored is not None
    assert stored["id"] == "education_video_problems_generation"


def test_list_visible_workspaces_narrows_by_membership_and_binding(workspace_service, job_db):
    """#711: membership restricts to the user's member workspaces, a binding
    restricts to one workspace on top of it, None means unrestricted."""
    joined = workspace_service.create({"id": "visible_joined", "name": "Joined"})["id"]
    other = workspace_service.create({"id": "visible_other", "name": "Other"})["id"]
    user = job_db.create_user("visible-member", password_hash="x", role="member")
    job_db.upsert_workspace_member(joined, user["id"], "viewer")

    def ids(**kwargs):
        return {w["id"] for w in workspace_service.list_visible_workspaces(**kwargs)}

    assert ids(member_user_id=None, bound_workspace_id=None) >= {joined, other}
    assert ids(member_user_id=str(user["id"]), bound_workspace_id=None) == {joined}
    assert ids(member_user_id=None, bound_workspace_id=other) == {other}
    assert ids(member_user_id=str(user["id"]), bound_workspace_id=other) == set()
    assert ids(member_user_id=None, bound_workspace_id="") == set()
    # #881: the id set behind the listing; None means unrestricted (admins).
    visible = workspace_service.visible_workspace_ids
    assert visible(member_user_id=None, bound_workspace_id=None) is None
    assert visible(member_user_id=str(user["id"]), bound_workspace_id=None) == {joined}


def test_list_visible_workspaces_adds_only_current_user_roles(workspace_service, job_db):
    joined = workspace_service.create({"id": "role_joined", "name": "Joined"})["id"]
    workspace_service.create({"id": "role_other", "name": "Other"})
    user = job_db.create_user("role-member", password_hash="x", role="member")
    job_db.upsert_workspace_member(joined, user["id"], "viewer")

    listed = workspace_service.list_visible_workspaces(
        member_user_id=str(user["id"]),
        bound_workspace_id=None,
        current_user={"id": str(user["id"]), "role": "member"},
    )

    assert [(item["id"], item["current_user_role"]) for item in listed] == [(joined, "viewer")]
    admin_listed = workspace_service.list_visible_workspaces(
        member_user_id=None,
        bound_workspace_id=joined,
        current_user={"id": "admin-id", "role": "admin"},
    )
    assert admin_listed[0]["current_user_role"] == "admin"
    api_listed = workspace_service.list_visible_workspaces(
        member_user_id=None,
        bound_workspace_id=joined,
        current_user={"id": "api-token", "role": "member", "actor_scope": "api"},
    )
    assert api_listed[0]["current_user_role"] == "editor"
