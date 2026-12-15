"""Real scoped requests and ACP receipts for #1636 target-authoring UI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from scripts.e2e._expansion_seed import AcceptanceApi, _bootstrap
from scripts.e2e._studio_agent_authoring_admin_seed import (
    finish_admin_refresh,
    prepare_admin_refresh,
)
from scripts.e2e._studio_agent_authoring_sync_seed import seed_skill_shared_sync
from scripts.e2e._studio_agent_seed import (
    FAKE_AGENT,
    HOME_ID,
    _create_session,
    _scoped_token,
    _tool_step,
)
from server.app.services.skill_shared_snapshot import shared_materials_snapshot
from server.app.skills.skill_roots import skills_root

AUTHORING_AGENT = "acceptance-studio-authoring-agent"
AUTHORING_TARGET = "handoff_authoring_target"
WORKFLOW_TARGET = "handoff_workflow_target"


def _definition(workspace_id: str) -> str:
    return f"""schema_version: 2
key: {workspace_id}
label: 定向创作当前版本
nodes:
  _start:
    type: start
  review:
    type: agent
    label: 内容审核
    execution:
      runtime: velites
      prompt: 当前提示词
      prompt_mode: append
  transform:
    type: code
    label: 内容转换
edges:
  - from: _start
    to: review
  - from: review
    to: transform
"""


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    return result.stdout.strip()


def _register_agents(admin: AcceptanceApi, root: Path, script: Path, steps: list[dict]) -> None:
    data_dir = root / "data" / "e2e-run-expansion"
    script.write_text(
        json.dumps({"session_id": "acceptance-authoring", "on_prompt": steps}),
        encoding="utf-8",
    )
    command = [sys.executable, str(root / "tests" / "helpers" / "fake_acp_agent.py")]
    result = admin.put(
        "/api/admin/studio-agents",
        {
            "api_base": admin.base_url,
            "agents": [
                {
                    "id": FAKE_AGENT,
                    "label": "Acceptance Studio Agent",
                    "command": command[0],
                    "args": [command[1], str(data_dir / "studio-agent-main.json")],
                },
                {
                    "id": AUTHORING_AGENT,
                    "label": "Acceptance Target Authoring Agent",
                    "command": command[0],
                    "args": [command[1], str(script)],
                },
            ],
        },
    )
    if len(result.get("agents", [])) != 2:
        raise RuntimeError(f"Unable to register authoring Studio agent: {result}")


def seed_studio_agent_authoring_environment(
    root: Path,
    base_url: str,
    expansion: dict[str, Any],
    studio: dict[str, Any],
    *,
    admin_username: str,
    admin_password: str,
    editor_username: str,
    editor_password: str,
) -> dict[str, Any]:
    admin = AcceptanceApi(base_url)
    _bootstrap(admin, admin_username, admin_password)
    editor = AcceptanceApi(base_url)
    editor.post("/api/auth/login", {"username": editor_username, "password": editor_password})
    admin_refresh = prepare_admin_refresh(admin, root, _definition)
    for target, name in (
        (AUTHORING_TARGET, "验收创作目标"),
        (WORKFLOW_TARGET, "验收 Workflow 目标"),
    ):
        admin.post("/api/workspaces", {"id": target, "name": name})
        for user_id, role in (
            (studio["editor_user_id"], "editor"),
            (expansion["viewer_user_id"], "viewer"),
        ):
            admin.put(f"/api/workspaces/{target}/members", {"user_id": user_id, "role": role})
        saved = admin.put(
            f"/api/workspaces/{target}/workflow-draft",
            {"definition_yaml": _definition(target), "base_generation": 0},
        )
        if saved.get("generation") != 1:
            raise RuntimeError(f"Unable to seed target draft: {saved}")

    admin.put(
        f"/api/workspaces/{AUTHORING_TARGET}/nodes/transform/code",
        {"code": 'def run(ctx):\n    return {"version": "current"}\n'},
    )
    code = admin.get(f"/api/workspaces/{AUTHORING_TARGET}/nodes/transform/code")
    skill_repo = skills_root() / AUTHORING_TARGET / "review"
    skill_repo.mkdir(parents=True)
    (skill_repo / "SKILL.md").write_text("# 当前审核说明\n", encoding="utf-8")
    (skill_repo / "README.md").write_text("# 当前 README\n", encoding="utf-8")
    (skill_repo / "assets").mkdir()
    (skill_repo / "assets" / "notes.txt").write_text("当前 assets 文本\n", encoding="utf-8")
    (skill_repo / "references").mkdir()
    (skill_repo / "references" / "keep.md").write_text("保留文件\n", encoding="utf-8")
    (skill_repo / "references" / "output-contract.md").write_text(
        "# Output contract\n", encoding="utf-8"
    )
    (skill_repo / "scripts").mkdir()
    (skill_repo / "scripts" / "validate_output.py").write_text(
        "raise SystemExit(0)\n", encoding="utf-8"
    )
    seed_skill_shared_sync(skill_repo)
    _git(skill_repo, "init")
    _git(skill_repo, "add", ".")
    _git(
        skill_repo,
        "-c",
        "user.name=Acceptance",
        "-c",
        "user.email=accept@example.invalid",
        "commit",
        "-m",
        "initial",
    )
    _git(skill_repo, "tag", "v1")
    expected_head = _git(skill_repo, "rev-parse", "HEAD")
    current_files, snapshot_hash, metadata = shared_materials_snapshot(AUTHORING_TARGET)
    current_map = next(item["content"] for item in current_files if item["path"] == "map.json")
    scoped = AcceptanceApi(base_url)
    scoped.session.headers["Authorization"] = (
        f"Bearer {_scoped_token(root / 'data' / 'e2e-run-expansion' / 'studio-agent-main.json')}"
    )

    def create(target: str, action: dict[str, Any], key: str) -> dict[str, Any]:
        return scoped.post(
            f"/api/studio-agent/tools/target-workspaces/{target}/action-requests",
            {"action": action, "idempotency_key": key},
        )["request"]

    script = root / "data" / "e2e-run-expansion" / "studio-agent-authoring.json"

    workflow_action = {
        "kind": "workflow_draft_save",
        "definition_yaml": _definition(WORKFLOW_TARGET)
        .replace("定向创作当前版本", "Agent 建议 Workflow")
        .replace("当前提示词", "Agent 建议的完整提示词"),
        "expected_base_generation": 1,
    }
    requests = {
        "workflow": create(WORKFLOW_TARGET, workflow_action, "acceptance-authoring-workflow-v1"),
        "code": create(
            AUTHORING_TARGET,
            {
                "kind": "node_code_draft_save",
                "node_key": "transform",
                "code": (
                    "def run(ctx):\n    # "
                    + "长内容" * 1000
                    + '\n    return {"version": "agent"}\n'
                ),
                "expected_draft_hash": code["draft_code_hash"],
                "change_note": "更新返回值与审核标记",
            },
            "acceptance-authoring-code-v1",
        ),
        "prompt": create(
            AUTHORING_TARGET,
            {
                "kind": "node_prompt_save",
                "node_key": "review",
                "prompt": "Agent 建议的自定义 Prompt",
                "prompt_mode": "overwrite",
                "expected_base_generation": 1,
            },
            "acceptance-authoring-prompt-v1",
        ),
        "skill": create(
            AUTHORING_TARGET,
            {
                "kind": "skill_version_save",
                "skill_key": f"{AUTHORING_TARGET}/review",
                "files": [
                    {"path": "SKILL.md", "content": "# Agent 审核说明\n\n保留既有参考文件。\n"},
                    {"path": "README.md", "content": "# Agent 更新 README\n"},
                    {"path": "assets/notes.txt", "content": "Agent 更新 assets 文本\n"},
                    {"path": "assets/new.txt", "content": "Agent 新增 assets 文本\n"},
                ],
                "new_tag": "v2",
                "message": "完善审核步骤，保留未列出的参考文件",
                "expected_head": expected_head,
            },
            "acceptance-authoring-skill-v1",
        ),
        "shared": create(
            AUTHORING_TARGET,
            {
                "kind": "shared_materials_save",
                "files": [
                    {"path": "map.json", "content": current_map},
                    {"path": "references/new.md", "content": "Agent 新增共享参考\n"},
                    *(
                        {"path": item["path"], "content": item["content"]}
                        for item in current_files
                        if item["path"] not in {"map.json", "references/old.md"}
                    ),
                ],
                "expected_snapshot_hash": snapshot_hash,
                "expected_snapshot_generation": metadata.generation,
            },
            "acceptance-authoring-shared-v1",
        ),
        "conflict": create(
            WORKFLOW_TARGET,
            workflow_action
            | {
                "definition_yaml": workflow_action["definition_yaml"].replace(
                    "Agent 建议 Workflow", "冲突前的旧建议"
                )
            },
            "acceptance-authoring-workflow-conflict-v1",
        ),
    }
    steps = [
        {
            "notify": {
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "text",
                    "text": "已根据任务整理五类具体内容建议。请逐项查看变更并分别保存；不会直接发布或运行。",
                },
            }
        }
    ]
    for key, title in (
        ("workflow", "request_workflow_draft_save"),
        ("code", "request_node_code_draft_save"),
        ("prompt", "request_node_prompt_save"),
        ("skill", "request_skill_version_save"),
        ("shared", "request_shared_materials_save"),
        ("conflict", "request_workflow_draft_save"),
    ):
        steps.append(_tool_step(f"call-authoring-{key}", title, requests[key]))
    _register_agents(admin, root, script, steps)
    admin_refresh = finish_admin_refresh(admin, admin_refresh)
    session_id = _create_session(editor, AUTHORING_AGENT)
    editor.request(
        "PATCH",
        f"/api/workspaces/{HOME_ID}/studio-chat/sessions/{session_id}",
        json={"title": "五类定向创作"},
    )
    return {
        "session_id": session_id,
        "agent_id": AUTHORING_AGENT,
        "home_workspace_id": HOME_ID,
        "target_workspace_id": AUTHORING_TARGET,
        "workflow_target_workspace_id": WORKFLOW_TARGET,
        "requests": {key: value["id"] for key, value in requests.items()},
        "request_payloads": requests,
        "admin_refresh": admin_refresh,
    }
