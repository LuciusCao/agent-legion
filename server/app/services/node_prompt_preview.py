"""Node prompt preview and draft-prompt editing services.

``execution.prompt`` semantics: empty means the platform auto-assembles the
default node instructions; a non-empty value replaces the default wholesale.
The preview mirrors ``render_command_spec`` exactly — same ``build_prompt``
call, same ``{job_dir}``/``{skill_dir}`` placeholders — so what Studio (or an
authoring agent) sees is what the runtime ships.

All DB access goes through the JobQueries facade (BOUNDARY-DATA-001).
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from server.app.jobs import JobQueries
from server.app.services.agent_node_profile import resolve_agent_node_profile
from server.app.services.agent_node_profile_catalog import legacy_agent_catalog
from server.app.services.job_errors import ConflictError, InvalidOperationError, NotFoundError
from server.app.services.workflow_draft_cas import save_workflow_draft_if_unchanged
from server.app.services.workflow_drafts import (
    workflow_definition_from_stored_yaml_string,
    workflow_definition_from_yaml_string,
)
from server.app.workflows.definition import workflow_definition_from_dict
from server.app.workflows.node_prompt import build_default_node_instructions
from server.app.workflows.pi_protocol import (
    JOB_DIR_PLACEHOLDER,
    SKILL_DIR_PLACEHOLDER,
    build_platform_envelope,
    build_prompt,
)
from server.app.workflows.revision_format import definition_to_yaml
from server.app.workflows.schema import (
    WorkflowDefinition,
    WorkflowDefinitionError,
    WorkflowNode,
)

_PREVIEW_JOB_ID = "<job_id>"


def _definition_for_preview(
    job_db: JobQueries, workspace_id: str, definition_yaml: str | None
) -> WorkflowDefinition:
    if definition_yaml and definition_yaml.strip():
        try:
            return workflow_definition_from_yaml_string(definition_yaml)
        except WorkflowDefinitionError as exc:
            raise InvalidOperationError(str(exc)) from exc
    workspace = job_db.get_workspace(workspace_id)
    if workspace is None:
        raise NotFoundError("Workspace not found")
    revision = job_db.get_active_workflow_revision(workspace_id, workspace_id)
    if revision is None:
        raise NotFoundError("No active workflow revision")
    return workflow_definition_from_dict(json.loads(str(revision["definition_json"])))


def _locate_executable_node(definition: WorkflowDefinition, node_key: str) -> WorkflowNode:
    node = definition.nodes.get(node_key)
    if node is None:
        raise NotFoundError(f"Unknown workflow node: {node_key}")
    if node.node_type == "start":
        raise InvalidOperationError(
            f"Start node {node_key!r} never executes and has no agent prompt"
        )
    return node


def _skill_key_for_node(job_db: JobQueries, workspace_id: str, node: WorkflowNode) -> str | None:
    """Node skill binding wins (#76); the node profile's skill is the legacy fallback.

    Only ``type: agent`` nodes dispatch through an Agent (#284): a code node
    never runs skill content, so even a declared binding is ignored here.
    """
    if node.node_type != "agent":
        return None
    if node.skill is not None:
        return node.skill.key
    profile = resolve_agent_node_profile(node, legacy_agent_catalog(job_db, workspace_id))
    return (profile.skill or None) if profile is not None else None


def _preview_payload(job_db: JobQueries, workspace_id: str, node: WorkflowNode) -> dict[str, Any]:
    skill_key = _skill_key_for_node(job_db, workspace_id, node)
    custom = node.execution.prompt
    # #513：模式随定义（append=默认+自定义，overwrite=仅自定义）；空归一
    # 为 append。编辑器的说明文案与徽标据此渲染。
    prompt_mode = node.execution.prompt_mode or "append"
    default_instructions = build_default_node_instructions(
        node_key=node.key,
        label=node.label or node.key,
        capability=node.capability,
        skill=skill_key or "",
        inputs=node.inputs,
        expected_outputs=node.outputs,
    )
    manifest = {
        "job_id": _PREVIEW_JOB_ID,
        "node_key": node.key,
        "node_label": node.label or node.key,
        "capability": node.capability,
        "skill": skill_key or "",
        "inputs": list(node.inputs),
        "expected_outputs": list(node.outputs),
        "additional_prompt": custom,
        "prompt_mode": prompt_mode,
    }
    effective_prompt = build_prompt(
        manifest,
        job_dir=Path(JOB_DIR_PLACEHOLDER),
        skill_dir=Path(SKILL_DIR_PLACEHOLDER),
    )
    # #513：平台提示词面板只显示不可修改的信封半区（不含节点指令尾巴，
    # 否则节点指令在面板里出现两次）；effective_prompt 仍返回完整拼接，
    # 供需要「运行时整串」的消费方（MCP 工具等）。
    platform_prompt = build_platform_envelope(
        manifest,
        job_dir=Path(JOB_DIR_PLACEHOLDER),
        skill_dir=Path(SKILL_DIR_PLACEHOLDER),
    )
    return {
        "effective_prompt": effective_prompt,
        "platform_prompt": platform_prompt,
        "default_instructions": default_instructions,
        "custom_instructions": custom,
        "is_default": not custom.strip(),
        "prompt_mode": prompt_mode,
        "skill_key": skill_key,
    }


def preview_node_prompt(
    job_db: JobQueries,
    workspace_id: str,
    node_key: str,
    definition_yaml: str | None = None,
) -> dict[str, Any]:
    definition = _definition_for_preview(job_db, workspace_id, definition_yaml)
    node = _locate_executable_node(definition, node_key)
    return _preview_payload(job_db, workspace_id, node)


def save_node_prompt(
    job_db: JobQueries,
    workspace_id: str,
    node_key: str,
    prompt: str,
    prompt_mode: str | None = None,
    *,
    expected_base_generation: int | None = None,
) -> dict[str, Any]:
    """Write ``execution.prompt`` (and optionally ``prompt_mode``) into the draft.

    The edit bases on the current canvas draft when one exists, otherwise on
    the active revision's canonical YAML; an empty prompt clears the key so
    the node falls back to the auto-assembled default instructions. #513:
    ``prompt_mode`` (append/overwrite) may be set alongside; ``None`` leaves
    the stored mode untouched. The new draft is fully built and validated
    before the single upsert applies it. The save is compare-and-set on the
    read-time draft generation (#1226 五轮收口), or the caller's explicitly
    frozen ``expected_base_generation``: a publish (or another save)
    advancing the generation between the read and the write refuses this
    stale-base write with a conflict instead of resurrecting the deleted
    content or overwriting a newer draft.
    """
    draft = job_db.get_workspace_workflow_draft_state(workspace_id)
    # 默认 base 与内容来自同一原子快照；显式 expected base 只作冻结断言，
    # 不会被刚读到的较新代次替换。读-判-写之间推进代次仍由落库 CAS 拒绝。
    current_generation = int(draft["generation"])
    base_generation = (
        current_generation if expected_base_generation is None else expected_base_generation
    )
    if current_generation != base_generation:
        raise ConflictError("Workflow draft base generation changed; reload and retry")
    base_yaml = draft["definition_yaml"]
    if base_yaml is not None:
        base_yaml = str(base_yaml)
    if base_yaml is None:
        workspace = job_db.get_workspace(workspace_id)
        if workspace is None:
            raise NotFoundError("Workspace not found")
        revision = job_db.get_active_workflow_revision(workspace_id, workspace_id)
        if revision is None:
            raise NotFoundError("No workflow draft or active revision to edit")
        base_definition = workflow_definition_from_dict(
            json.loads(str(revision["definition_json"]))
        )
    else:
        try:
            base_definition = workflow_definition_from_stored_yaml_string(base_yaml)
        except WorkflowDefinitionError as exc:
            raise InvalidOperationError(f"Current workflow draft is invalid: {exc}") from exc
    node = _locate_executable_node(base_definition, node_key)
    # codex P2 on #527：service 也可能被 MCP 等直接调用，写入口在应用前
    # 自行校验（HTTP 契约的 Literal 之外的第二道防线）——任意字符串写进
    # 草稿会留下一份无法再次加载/发布的定义。
    if prompt_mode is not None and prompt_mode not in ("append", "overwrite"):
        raise InvalidOperationError(
            f"prompt_mode must be 'append' or 'overwrite' (got {prompt_mode!r})"
        )
    updated_execution = replace(node.execution, prompt=prompt)
    if prompt_mode is not None:
        updated_execution = replace(updated_execution, prompt_mode=prompt_mode)
    updated_node = replace(node, execution=updated_execution)
    updated_definition = replace(
        base_definition, nodes={**base_definition.nodes, node_key: updated_node}
    )
    saved = save_workflow_draft_if_unchanged(
        job_db, workspace_id, definition_to_yaml(updated_definition), base_generation
    )
    return {
        "node_key": node_key,
        "is_default": not prompt.strip(),
        "prompt_mode": updated_execution.prompt_mode or "append",
        "definition_yaml": saved["definition_yaml"],
        "definition_hash": saved.get("definition_hash"),
        "generation": int(saved["generation"]),
        "updated_at": saved.get("updated_at"),
    }
