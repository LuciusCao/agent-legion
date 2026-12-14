"""Explicit target-workspace read-only MCP tools (#1569)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from urllib.parse import quote, urlencode

from mcp.server.fastmcp import FastMCP

from server.app.mcp_server.config import McpServerConfig
from server.app.mcp_server.skill_tool_common import _skill_key_path
from server.app.mcp_server.tool_client import ToolClient

ClientFactory = Callable[[], Awaitable[tuple[McpServerConfig, ToolClient]]]


def _target(workspace_id: str) -> str:
    return f"/target-workspaces/{quote(workspace_id, safe='')}"


def _query(params: dict[str, object]) -> str:
    pairs = {key: value for key, value in params.items() if value is not None}
    return f"?{urlencode(pairs)}" if pairs else ""


def register_cross_workspace_tools(mcp: FastMCP, client_factory: ClientFactory) -> None:
    @mcp.tool(structured_output=False)
    async def list_accessible_workspaces() -> str:
        """List workspaces visible to the initiating user, with effective_role
        and the run token's home_workspace_id. Non-member workspaces are omitted.
        Read-only; use the returned id as target_workspace_id for target tools."""
        _, client = await client_factory()
        return await client.call("GET", "/accessible-workspaces")

    @mcp.tool(structured_output=False)
    async def get_target_active_workflow(target_workspace_id: str) -> str:
        """Read the explicit target workspace's active revision, structured
        workflow and sanitized definition YAML. Node config/config_schema are
        included; vault values and reference names become secret_set markers.
        Requires the initiating user's current viewer access on that target."""
        _, client = await client_factory()
        return await client.call("GET", f"{_target(target_workspace_id)}/workflow/active")

    @mcp.tool(structured_output=False)
    async def get_target_skill(
        target_workspace_id: str, skill_key: str, ref: str | None = None
    ) -> str:
        """Read display content for a skill visible in the explicit target.
        The key keeps its workspace/group ownership checks. No ref reads the
        working tree at HEAD; a tag previews immutable committed content.
        This never exports an editing snapshot, saves a version or moves a lock."""
        _, client = await client_factory()
        path = f"{_target(target_workspace_id)}/skills/{_skill_key_path(skill_key)}"
        return await client.call("GET", path + _query({"ref": ref}))

    @mcp.tool(structured_output=False)
    async def get_target_node_code(target_workspace_id: str, node_key: str) -> str:
        """Read effective and draft code for one node of the explicit target.
        This never saves a draft or publishes code."""
        _, client = await client_factory()
        path = f"{_target(target_workspace_id)}/nodes/{quote(node_key, safe='')}/code"
        return await client.call("GET", path)

    @mcp.tool(structured_output=False)
    async def list_target_jobs(
        target_workspace_id: str,
        status: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> str:
        """List recent jobs of the explicit target with optional status and
        keyset pagination. Requires current viewer access; read-only."""
        _, client = await client_factory()
        path = f"{_target(target_workspace_id)}/jobs"
        path += _query({"status": status, "limit": limit, "cursor": cursor})
        return await client.call("GET", path)

    @mcp.tool(structured_output=False)
    async def get_target_job_detail(target_workspace_id: str, job_id: str) -> str:
        """Read one job of the explicit target: trimmed summary, node/run state
        and artifact names. No action requests or effecting operations."""
        _, client = await client_factory()
        path = f"{_target(target_workspace_id)}/jobs/{quote(job_id, safe='')}"
        return await client.call("GET", path)

    @mcp.tool(structured_output=False)
    async def get_target_node_logs(
        target_workspace_id: str,
        job_id: str,
        node_key: str | None = None,
        run_id: int | None = None,
    ) -> str:
        """Read sanitized, tail-capped logs for a job of the explicit target.
        Select an exact run_id, a node's latest run, or the latest failed run."""
        _, client = await client_factory()
        path = f"{_target(target_workspace_id)}/jobs/{quote(job_id, safe='')}/logs"
        path += _query({"node_key": node_key, "run_id": run_id})
        return await client.call("GET", path)

    @mcp.tool(structured_output=False)
    async def read_target_artifact(
        target_workspace_id: str, job_id: str, artifact_name: str
    ) -> str:
        """Read one named text artifact of a job in the explicit target,
        head-capped. No storage keys, local paths, or signed URLs are returned."""
        _, client = await client_factory()
        path = f"{_target(target_workspace_id)}/jobs/{quote(job_id, safe='')}"
        path += f"/artifacts/{quote(artifact_name, safe='')}"
        return await client.call("GET", path)

    @mcp.tool(structured_output=False)
    async def compare_target_jobs(target_workspace_id: str, job_id_a: str, job_id_b: str) -> str:
        """Compare two jobs belonging to the same explicit target workspace.
        Either a foreign or unknown job id produces the same 404."""
        _, client = await client_factory()
        path = f"{_target(target_workspace_id)}/jobs/compare"
        path += _query({"job_id_a": job_id_a, "job_id_b": job_id_b})
        return await client.call("GET", path)
