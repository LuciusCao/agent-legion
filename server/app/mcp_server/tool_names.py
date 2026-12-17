"""Authoritative manifest of studio-agent MCP tool names (issue #678).

The tool surface is registered in ``server.create_mcp_server`` through
cohesive sibling modules, and Studio chat consumes the names to recognize
agent-legion tool calls (permission auto-approve + the mcp_status smoke
signal, ``studio_chat/prompts.py``). A hand-copied list in the consumer
drifted 12 tools behind the registrations (#678) and silently degraded
those tools to human-confirmed permission. This module is the single
authority instead: adding, renaming, or removing a tool means editing this
set in the same change — ``tests/mcp_server/test_tool_names.py`` pins the
equality (FastMCP-registered names == this constant == the prompts-side
reference), so drift fails CI instead of shipping. Comments are free under
the effective-line budget, so the per-group annotations below stay generous
on purpose.
"""

from __future__ import annotations

from server.app.mcp_server.cross_workspace_authoring_tool_names import TARGET_AUTHORING_TOOL_NAMES

# Grouped by registering module, in create_mcp_server's registration order.
AGENT_LEGION_MCP_TOOL_NAMES: frozenset[str] = frozenset(
    {
        # studio_tools.py / node_code_tools.py: the local authoring playbook,
        # session-bound studio context, and the code-node draft pair.
        "get_authoring_guide",
        "get_studio_context",
        "save_node_code_draft",
        "get_node_code",
        # skill_tools.py: skill read / contract validation / local-repo
        # save-version / workspace skill-dir creation (#217, #633).
        "get_skill",
        "validate_skill",
        "save_skill_version",
        "create_skill",
        # shared_tools.py: workspace shared materials read / save / the
        # cross-row propagate sync (#633, #674).
        "get_shared_materials",
        "save_shared_materials",
        "sync_shared_materials",
        # prompt_tools.py: node prompt read / save on the workflow draft.
        "get_node_prompt",
        "save_node_prompt",
        # workflow_tools.py: active read / validate / compare / the
        # publish-request pair (#416).
        "get_active_workflow",
        "validate_workflow",
        "compare_workflow",
        "request_workflow_publish",
        "get_publish_request_status",
        # draft_tools.py: canvas workflow draft CAS get / save (#633).
        "get_workflow_draft",
        "save_workflow_draft",
        # preview_tools.py: local preview guide, context / panel reads, and
        # the panel draft save (#328).
        "get_preview_guide",
        "get_preview_context",
        "get_preview_panel",
        "save_preview_panel_draft",
        # agent_tools.py: read-only historical Agent definitions and
        # runtime/model catalog visibility (#633).
        "get_agent_definitions",
        "get_runtime_models",
        "get_agent_runtimes",
        # job_tools.py: read-only job observation surface (#329).
        # get_job_context is conditionally registered (session-bound only,
        # #660); the contract test tolerates its absence for static configs
        # while everything else must register unconditionally.
        "get_job_context",
        "get_job_detail",
        "get_node_logs",
        "read_artifact",
        "list_jobs",
        "compare_jobs",
        # cross_workspace_tools.py + cross_workspace_action_tools.py: explicit
        # target discovery/reads and pending requests; confirmation is full-session.
        "list_accessible_workspaces",
        "get_target_active_workflow",
        "get_target_skill",
        "get_target_node_code",
        "list_target_jobs",
        "get_target_job_detail",
        "get_target_node_logs",
        "read_target_artifact",
        "compare_target_jobs",
        "get_target_release_manifest",
        "list_target_release_manifest_revisions",
        "list_target_release_packages",
        "get_target_release_package",
        "list_target_release_package_jobs",
        "list_target_release_package_items",
        "preview_target_run_expansion",
        "get_target_job_input_sources",
        "request_release_manifest_update",
        "request_release_package_create",
        "request_package_share",
        "request_run_create",
        "request_run_expansion_resume",
        "request_node_code_publish",
        "get_target_action_request",
    }
).union(TARGET_AUTHORING_TOOL_NAMES)
