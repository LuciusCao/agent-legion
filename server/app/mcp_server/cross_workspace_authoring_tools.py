"""Base reads and pending-only tools for target Studio authoring (#1636)."""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from server.app.mcp_server.cross_workspace_tools import ClientFactory, _target
from server.app.mcp_server.tool_client import ToolClient


async def _post_action(
    client: ToolClient,
    target_workspace_id: str,
    action: dict[str, Any],
    idempotency_key: str,
    ttl_seconds: int,
) -> str:
    return await client.call(
        "POST",
        f"{_target(target_workspace_id)}/action-requests",
        {
            "action": action,
            "idempotency_key": idempotency_key,
            "ttl_seconds": ttl_seconds,
        },
    )


def register_cross_workspace_authoring_tools(mcp: FastMCP, client_factory: ClientFactory) -> None:
    @mcp.tool(structured_output=False)
    async def get_target_workflow_draft(target_workspace_id: str) -> str:
        """Read the target's unpublished draft and atomic base generation."""
        _, client = await client_factory()
        return await client.call("GET", f"{_target(target_workspace_id)}/workflow/draft")

    @mcp.tool(structured_output=False)
    async def get_target_shared_materials(target_workspace_id: str) -> str:
        """Read a lossless full-state snapshot and its content hash."""
        _, client = await client_factory()
        return await client.call("GET", f"{_target(target_workspace_id)}/skills-shared")

    @mcp.tool(structured_output=False)
    async def request_workflow_draft_save(
        target_workspace_id: str,
        definition_yaml: str,
        expected_base_generation: int,
        idempotency_key: str,
        ttl_seconds: int = 3600,
    ) -> str:
        """Park a draft-only save for full-session confirmation; never publish."""
        _, client = await client_factory()
        action = {
            "kind": "workflow_draft_save",
            "definition_yaml": definition_yaml,
            "expected_base_generation": expected_base_generation,
        }
        return await _post_action(client, target_workspace_id, action, idempotency_key, ttl_seconds)

    @mcp.tool(structured_output=False)
    async def request_node_code_draft_save(
        target_workspace_id: str,
        node_key: str,
        code: str,
        expected_draft_hash: str | None,
        idempotency_key: str,
        change_note: str | None = None,
        ttl_seconds: int = 3600,
    ) -> str:
        """Park a node-code draft CAS; null expected hash asserts no draft."""
        _, client = await client_factory()
        action = {
            "kind": "node_code_draft_save",
            "node_key": node_key,
            "code": code,
            "expected_draft_hash": expected_draft_hash,
        }
        if change_note is not None:
            action["change_note"] = change_note
        return await _post_action(client, target_workspace_id, action, idempotency_key, ttl_seconds)

    @mcp.tool(structured_output=False)
    async def request_node_prompt_save(
        target_workspace_id: str,
        node_key: str,
        prompt: str,
        expected_base_generation: int,
        idempotency_key: str,
        prompt_mode: str | None = None,
        ttl_seconds: int = 3600,
    ) -> str:
        """Park a prompt draft edit bound to the caller's frozen generation."""
        _, client = await client_factory()
        action = {
            "kind": "node_prompt_save",
            "node_key": node_key,
            "prompt": prompt,
            "expected_base_generation": expected_base_generation,
        }
        if prompt_mode is not None:
            action["prompt_mode"] = prompt_mode
        return await _post_action(client, target_workspace_id, action, idempotency_key, ttl_seconds)

    @mcp.tool(structured_output=False)
    async def request_skill_version_save(
        target_workspace_id: str,
        skill_key: str,
        files: list[dict[str, str]],
        new_tag: str,
        message: str,
        expected_head: str,
        idempotency_key: str,
        ttl_seconds: int = 3600,
    ) -> str:
        """Park a local commit/tag at expected HEAD; locks are never changed."""
        _, client = await client_factory()
        action = {
            "kind": "skill_version_save",
            "skill_key": skill_key,
            "files": files,
            "new_tag": new_tag,
            "message": message,
            "expected_head": expected_head,
        }
        return await _post_action(client, target_workspace_id, action, idempotency_key, ttl_seconds)

    @mcp.tool(structured_output=False)
    async def request_shared_materials_save(
        target_workspace_id: str,
        files: list[dict[str, str]],
        expected_snapshot_hash: str,
        expected_snapshot_generation: int,
        idempotency_key: str,
        ttl_seconds: int = 3600,
    ) -> str:
        """Park one full-state staged swap; no skill propagation or relock."""
        _, client = await client_factory()
        action = {
            "kind": "shared_materials_save",
            "files": files,
            "expected_snapshot_hash": expected_snapshot_hash,
            "expected_snapshot_generation": expected_snapshot_generation,
        }
        return await _post_action(client, target_workspace_id, action, idempotency_key, ttl_seconds)
