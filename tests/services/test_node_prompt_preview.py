"""node_prompt_preview 服务：effective prompt 预览与 draft YAML prompt 编辑。

execution.prompt 语义：空 = 自动组装默认指令（is_default）；非空 = 整段
替代默认指令。预览与 render_command_spec 同一条 build_prompt 路径
（{job_dir}/{skill_dir} 占位符）。
"""

from __future__ import annotations

import pytest

from server.app.agent_catalog import AgentDefinition
from server.app.services.job_errors import InvalidOperationError, NotFoundError
from server.app.services.node_prompt_preview import preview_node_prompt, save_node_prompt
from tests.helpers import (
    publish_agent_definition,
    publish_builtin_revision,
    save_agent_definition_draft,
)

_WORKFLOW_KEY = "education_video_problems_generation"
_DEMO_SKILL = "education-video-problems-generation/write-script"

_DRAFT_YAML = """
key: draft_flow
label: Draft Flow
nodes:
  write_script:
    label: 撰写脚本
    type: agent
    capability: write_script
    skill: education-video-problems-generation/write-script
    inputs: [knowledge_point.json]
    outputs: [script.md]
    execution:
      prompt: Follow the house style.
"""

_DRAFT_YAML_NO_SKILL = """
key: draft_flow
label: Draft Flow
nodes:
  write_script:
    label: 撰写脚本
    capability: write_script
    inputs: [knowledge_point.json]
    outputs: [script.md]
    execution:
      prompt: Follow the house style.
"""

_CUSTOM_NODE_YAML = """
key: draft_flow
label: Draft Flow
nodes:
  custom_node:
    label: Custom
    type: agent
    capability: custom_cap
    outputs: [out.json]
"""

_CUSTOM_NODE_SKILL_YAML = """
key: draft_flow
label: Draft Flow
nodes:
  custom_node:
    label: Custom
    type: agent
    capability: custom_cap
    skill: node-bound/skill
    outputs: [out.json]
"""


def _workspace(job_db, name: str) -> str:
    workspace = job_db.create_workspace(name)
    publish_builtin_revision(job_db, str(workspace["id"]))
    return str(workspace["id"])


def _workspace_with_agent_skill(job_db, name: str) -> str:
    """Workspace whose published Agent for ``custom_cap`` carries a legacy skill."""
    workspace = job_db.create_workspace(name)
    workspace_id = str(workspace["id"])
    saved = save_agent_definition_draft(
        job_db.dsn_identity,
        workspace_id,
        "custom-agent-v1",
        AgentDefinition(capability="custom_cap", runtime="velites", skill="agent/legacy-skill"),
    )
    publish_agent_definition(
        job_db.dsn_identity, workspace_id, "custom-agent-v1", saved.definition_hash
    )
    return workspace_id


def test_preview_active_revision_defaults(job_db) -> None:
    workspace_id = _workspace(job_db, "ws-prompt-default")

    payload = preview_node_prompt(job_db, workspace_id, "write_script")

    assert payload["is_default"] is True
    assert payload["custom_instructions"] == ""
    # publish_builtin_revision 发布自含 demo DAG：write_script 节点自带
    # skill 绑定（#76），无需 AgentDefinition 历史行。
    assert payload["skill_key"] == _DEMO_SKILL
    assert "撰写教学视频脚本" in payload["default_instructions"]
    assert f"`{_DEMO_SKILL}`" in payload["default_instructions"]
    effective = payload["effective_prompt"]
    assert "Job ID: <job_id>" in effective
    assert "Working directory: {job_dir}" in effective
    assert "Skill directory: {skill_dir}" in effective
    assert "- knowledge_point.json" in effective
    assert "- script.md" in effective
    assert payload["default_instructions"] in effective


def test_save_node_prompt_reads_stored_legacy_draft(job_db) -> None:
    import json

    import yaml

    from server.app.services.workflow_revision_format import definition_to_yaml
    from server.app.workflows.definition import workflow_definition_from_dict

    workspace_id = _workspace(job_db, "ws-prompt-stored-legacy")
    active = job_db.get_active_workflow_revision(workspace_id, _WORKFLOW_KEY)
    definition = workflow_definition_from_dict(json.loads(str(active["definition_json"])))
    raw = yaml.safe_load(definition_to_yaml(definition))
    raw["execution"] = {"provider": "legacy-provider"}
    legacy_yaml = yaml.safe_dump(raw)
    job_db.upsert_workspace_workflow_draft(workspace_id, legacy_yaml)

    saved = save_node_prompt(job_db, workspace_id, "write_script", "Stored draft prompt.")

    assert saved["is_default"] is False
    assert "prompt: Stored draft prompt." in saved["definition_yaml"]
    before = job_db.get_workspace_workflow_draft_state(workspace_id)
    assert int(before["generation"]) == 2
    assert before["definition_yaml"] != legacy_yaml


def test_preview_definition_yaml_override_with_custom_prompt(job_db) -> None:
    workspace_id = _workspace(job_db, "ws-prompt-custom")

    payload = preview_node_prompt(job_db, workspace_id, "write_script", _DRAFT_YAML)

    assert payload["is_default"] is False
    assert payload["custom_instructions"] == "Follow the house style."
    # #513：默认 append——默认指令与自定义内容都在；信封保留。
    assert payload["prompt_mode"] == "append"
    assert "Node instructions:\n" in payload["effective_prompt"]
    assert payload["default_instructions"] in payload["effective_prompt"]
    assert payload["effective_prompt"].endswith("Follow the house style.\n")
    assert "Job ID: <job_id>" in payload["effective_prompt"]
    # 草稿节点自带 skill 绑定时优先于 Agent 定义（与 definition_yaml 同行）。
    assert payload["skill_key"] == _DEMO_SKILL


def test_preview_prefers_the_node_skill_binding(job_db) -> None:
    workspace_id = _workspace_with_agent_skill(job_db, "ws-prompt-node-skill")

    payload = preview_node_prompt(job_db, workspace_id, "custom_node", _CUSTOM_NODE_SKILL_YAML)

    assert payload["skill_key"] == "node-bound/skill"


def test_preview_falls_back_to_the_agent_definition_skill(job_db) -> None:
    workspace_id = _workspace_with_agent_skill(job_db, "ws-prompt-agent-skill")

    payload = preview_node_prompt(job_db, workspace_id, "custom_node", _CUSTOM_NODE_YAML)

    assert payload["skill_key"] == "agent/legacy-skill"


def test_preview_unbound_capability_has_no_skill_key(job_db) -> None:
    workspace = job_db.create_workspace("ws-prompt-unbound")
    del workspace  # 只需 workspace 行存在；definition_yaml 显式给出定义。

    payload = preview_node_prompt(job_db, "ws-prompt-unbound", "write_script", _DRAFT_YAML_NO_SKILL)

    assert payload["skill_key"] is None
    assert "loaded node skill" in payload["default_instructions"]


def test_preview_code_node_ignores_matching_agent_skill(job_db) -> None:
    """Codex P1 sweep on PR #288: a type=code node sharing its capability
    with a published Agent never previews against the Agent's skill."""
    workspace_id = _workspace(job_db, "ws-prompt-code-node")

    payload = preview_node_prompt(
        job_db, workspace_id, "write_script", _DRAFT_YAML.replace("type: agent", "type: code")
    )

    assert payload["skill_key"] is None
    assert "loaded node skill" in payload["default_instructions"]


def test_preview_unknown_node_raises_not_found(job_db) -> None:
    workspace_id = _workspace(job_db, "ws-prompt-unknown-node")

    with pytest.raises(NotFoundError, match="Unknown workflow node"):
        preview_node_prompt(job_db, workspace_id, "no_such_node")


def test_preview_start_node_is_rejected(job_db) -> None:
    workspace_id = _workspace(job_db, "ws-prompt-start")

    with pytest.raises(InvalidOperationError, match="never executes"):
        preview_node_prompt(job_db, workspace_id, "_start")


def test_preview_without_revision_or_workspace_raises_not_found(job_db) -> None:
    workspace = job_db.create_workspace("ws-prompt-no-rev")
    assert workspace["id"]

    with pytest.raises(NotFoundError, match="No active workflow revision"):
        preview_node_prompt(job_db, "ws-prompt-no-rev", "write_script")
    with pytest.raises(NotFoundError, match="Workspace not found"):
        preview_node_prompt(job_db, "ws-missing", "write_script")


def test_preview_invalid_yaml_raises_invalid_operation(job_db) -> None:
    with pytest.raises(InvalidOperationError):
        preview_node_prompt(job_db, "ws-whatever", "n", "- just\n- a\n- list\n")


def test_save_node_prompt_bases_on_active_revision_when_no_draft(job_db) -> None:
    workspace_id = _workspace(job_db, "ws-prompt-save")

    saved = save_node_prompt(job_db, workspace_id, "write_script", "Follow the house style.")

    assert saved["is_default"] is False
    assert saved["updated_at"]
    draft = job_db.get_workspace_workflow_draft(workspace_id)
    assert draft is not None
    assert "prompt: Follow the house style." in draft["definition_yaml"]
    # 编辑后的 draft 立即可预览：is_default 翻转为自定义。
    payload = preview_node_prompt(job_db, workspace_id, "write_script", draft["definition_yaml"])
    assert payload["is_default"] is False
    assert payload["custom_instructions"] == "Follow the house style."


def test_save_node_prompt_empty_clears_back_to_default(job_db) -> None:
    workspace_id = _workspace(job_db, "ws-prompt-clear")
    save_node_prompt(job_db, workspace_id, "write_script", "Custom text")

    cleared = save_node_prompt(job_db, workspace_id, "write_script", "")

    assert cleared["is_default"] is True
    draft = job_db.get_workspace_workflow_draft(workspace_id)
    assert draft is not None
    assert "prompt:" not in draft["definition_yaml"]
    payload = preview_node_prompt(job_db, workspace_id, "write_script", draft["definition_yaml"])
    assert payload["is_default"] is True


def test_save_node_prompt_edits_existing_draft_without_touching_other_nodes(job_db) -> None:
    workspace_id = _workspace(job_db, "ws-prompt-keep")
    save_node_prompt(job_db, workspace_id, "write_script", "Script rules")

    save_node_prompt(job_db, workspace_id, "generate_questions", "Question rules")

    draft = job_db.get_workspace_workflow_draft(workspace_id)
    assert draft is not None
    assert "Script rules" in draft["definition_yaml"]
    assert "Question rules" in draft["definition_yaml"]


def test_save_node_prompt_rejects_invalid_prompt_mode(job_db) -> None:
    """codex P2 on #527：非法 prompt_mode 在写草稿前拒绝——不留无法加载的草稿。"""
    workspace_id = _workspace(job_db, "ws-prompt-save-mode")

    with pytest.raises(InvalidOperationError, match="prompt_mode must be"):
        save_node_prompt(job_db, workspace_id, "write_script", "x", prompt_mode="append-ish")
    # 合法值放行（append/overwrite）。
    result = save_node_prompt(job_db, workspace_id, "write_script", "x", prompt_mode="overwrite")
    assert result["prompt_mode"] == "overwrite"


def test_save_node_prompt_conflicts_when_a_publish_deleted_the_draft_mid_edit(
    job_db, monkeypatch
) -> None:
    """#1226 五轮 P1：save_node_prompt 读到草稿后、落盘前，发布删了草稿行
    并推进草稿代次——这次写入的 CAS base 是发布前代次，必须 409
    （DraftConflictError）而不是把旧内容重建为草稿权威。"""
    from server.app.services import node_prompt_preview as prompt_module
    from server.app.services.job_errors import DraftConflictError

    workspace_id = _workspace(job_db, "ws-prompt-generation")
    save_node_prompt(job_db, workspace_id, "write_script", "v1")

    real_cas_save = prompt_module.save_workflow_draft_if_unchanged

    def publish_then_save(db, ws_id, yaml, base):
        # The interleave: the prompt edit was read/built from the draft, then
        # a publish deletes the row before the save lands.
        with db.connect() as conn:
            db.delete_workspace_workflow_draft(conn, ws_id)
        return real_cas_save(db, ws_id, yaml, base)

    monkeypatch.setattr(prompt_module, "save_workflow_draft_if_unchanged", publish_then_save)

    with pytest.raises(DraftConflictError):
        save_node_prompt(job_db, workspace_id, "write_script", "v2 in-flight")

    # The deleted row was not resurrected.
    assert job_db.get_workspace_workflow_draft(workspace_id) is None


def test_save_node_prompt_empty_branch_bases_on_the_read_snapshot(job_db, monkeypatch) -> None:
    """#1226 六轮 codex P1（同族）：空草稿分支「读行（空）→ 另读取代次」
    之间落进并发保存时，CAS base 必须是内容读的同快照代次（0）——拿并发
    后的代次做 base 会 CAS 成功、静默覆盖从未看到的草稿。"""
    from server.app.jobs import JobQueries
    from server.app.services.job_errors import DraftConflictError

    workspace_id = _workspace(job_db, "ws-prompt-atomic-base")

    real_get_draft = JobQueries.get_workspace_workflow_draft

    def interleaved_get_draft(self, ws_id):
        row = real_get_draft(self, ws_id)
        # 并发交错点：内容读（空）与代次读之间，另一会话保存了草稿。
        self.upsert_workspace_workflow_draft(ws_id, _DRAFT_YAML)
        return row

    monkeypatch.setattr(JobQueries, "get_workspace_workflow_draft", interleaved_get_draft)
    # 修复后 save_node_prompt 改走原子读；两条读路径都挂上同一交错，
    # 使本测试在修复前后都能复现/钉住竞态。
    real_get_state = getattr(JobQueries, "get_workspace_workflow_draft_state", None)
    if real_get_state is not None:

        def interleaved_get_state(self, ws_id):
            state = real_get_state(self, ws_id)
            self.upsert_workspace_workflow_draft(ws_id, _DRAFT_YAML)
            return state

        monkeypatch.setattr(JobQueries, "get_workspace_workflow_draft_state", interleaved_get_state)

    with pytest.raises(DraftConflictError):
        save_node_prompt(job_db, workspace_id, "write_script", "x")

    # 并发草稿未被这次写入覆盖。
    assert job_db.get_workspace_workflow_draft(workspace_id)["definition_yaml"] == _DRAFT_YAML


def test_save_node_prompt_explicit_base_seven_to_eight_never_follows_newer(
    job_db, monkeypatch
) -> None:
    from server.app.services import node_prompt_preview as prompt_module
    from server.app.services.job_errors import ConflictError

    workspace_id = _workspace(job_db, "ws-prompt-explicit-base")
    for generation in range(7):
        save_node_prompt(
            job_db,
            workspace_id,
            "write_script",
            f"v{generation}",
            expected_base_generation=generation,
        )
    seen = []
    real_save = prompt_module.save_workflow_draft_if_unchanged

    def checked_save(db, ws_id, yaml, base):
        seen.append(base)
        return real_save(db, ws_id, yaml, base)

    monkeypatch.setattr(prompt_module, "save_workflow_draft_if_unchanged", checked_save)
    saved = save_node_prompt(job_db, workspace_id, "write_script", "v7", expected_base_generation=7)
    assert saved["generation"] == 8
    assert seen == [7]

    with pytest.raises(ConflictError, match="base generation changed"):
        save_node_prompt(job_db, workspace_id, "write_script", "stale", expected_base_generation=7)
    assert seen == [7]
    current = job_db.get_workspace_workflow_draft_state(workspace_id)
    assert int(current["generation"]) == 8
    assert "v7" in current["definition_yaml"]
    assert "stale" not in current["definition_yaml"]


def test_save_node_prompt_unknown_targets_raise_not_found(job_db) -> None:
    workspace_id = _workspace(job_db, "ws-prompt-save-404")
    job_db.create_workspace("ws-prompt-bare")

    with pytest.raises(NotFoundError, match="Unknown workflow node"):
        save_node_prompt(job_db, workspace_id, "no_such_node", "x")
    # 无 draft 且无 active revision 的 workspace：没有可编辑的基线。
    with pytest.raises(NotFoundError, match="No workflow draft or active revision"):
        save_node_prompt(job_db, "ws-prompt-bare", "write_script", "x")
    with pytest.raises(NotFoundError, match="Workspace not found"):
        save_node_prompt(job_db, "ws-missing", "write_script", "x")
