"""Target reads and pending-only release/run/node-code action tools."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from mcp.server.fastmcp import FastMCP

from server.app.mcp_server.cross_workspace_tools import ClientFactory, _query, _target
from server.app.mcp_server.tool_client import ToolClient


def register_cross_workspace_action_tools(mcp: FastMCP, client_factory: ClientFactory) -> None:
    @mcp.tool(structured_output=False)
    async def get_target_release_manifest(target_workspace_id: str) -> str:
        """Read the target's current release manifest revision and hash."""
        _, client = await client_factory()
        return await client.call("GET", f"{_target(target_workspace_id)}/release-manifest")

    @mcp.tool(structured_output=False)
    async def list_target_release_manifest_revisions(target_workspace_id: str) -> str:
        """List immutable release-manifest revisions of the explicit target."""
        _, client = await client_factory()
        return await client.call(
            "GET", f"{_target(target_workspace_id)}/release-manifest/revisions"
        )

    @mcp.tool(structured_output=False)
    async def list_target_release_packages(target_workspace_id: str, limit: int = 10) -> str:
        """List target release packages newest-first without storage metadata."""
        _, client = await client_factory()
        path = f"{_target(target_workspace_id)}/packages"
        return await client.call("GET", path + _query({"limit": limit}))

    @mcp.tool(structured_output=False)
    async def get_target_release_package(target_workspace_id: str, package_id: int) -> str:
        """Read one release package without local paths, storage keys or URLs."""
        _, client = await client_factory()
        return await client.call("GET", f"{_target(target_workspace_id)}/packages/{package_id}")

    @mcp.tool(structured_output=False)
    async def list_target_release_package_jobs(
        target_workspace_id: str, package_id: int, limit: int = 500, cursor: int | None = None
    ) -> str:
        """List frozen job results in one target release package."""
        _, client = await client_factory()
        path = f"{_target(target_workspace_id)}/packages/{package_id}/jobs"
        return await client.call("GET", path + _query({"limit": limit, "cursor": cursor}))

    @mcp.tool(structured_output=False)
    async def list_target_release_package_items(
        target_workspace_id: str, package_id: int, limit: int = 500, cursor: int | None = None
    ) -> str:
        """List frozen artifact identities in one target release package."""
        _, client = await client_factory()
        path = f"{_target(target_workspace_id)}/packages/{package_id}/items"
        return await client.call("GET", path + _query({"limit": limit, "cursor": cursor}))

    @mcp.tool(structured_output=False)
    async def preview_target_run_expansion(
        target_workspace_id: str, run_id: str, cursor: int = 0, limit: int = 100
    ) -> str:
        """Read the bounded expansion preview after planning reaches
        awaiting_confirmation. No internal planning spec is returned."""
        _, client = await client_factory()
        path = f"{_target(target_workspace_id)}/runs/{quote(run_id, safe='')}/items"
        return await client.call("GET", path + _query({"cursor": cursor, "limit": limit}))

    @mcp.tool(structured_output=False)
    async def get_target_job_input_sources(target_workspace_id: str, job_id: str) -> str:
        """Read target-owned generic lineage. Source identifiers are audit
        metadata only and never grant a second-hop source read."""
        _, client = await client_factory()
        path = f"{_target(target_workspace_id)}/jobs/{quote(job_id, safe='')}/input-sources"
        return await client.call("GET", path)

    async def _post_action(
        client: ToolClient,
        target_workspace_id: str,
        action: dict[str, Any],
        idempotency_key: str,
        ttl_seconds: int,
    ) -> str:
        path = f"{_target(target_workspace_id)}/action-requests"
        body = {
            "action": action,
            "idempotency_key": idempotency_key,
            "ttl_seconds": ttl_seconds,
        }
        return await client.call("POST", path, body)

    @mcp.tool(structured_output=False)
    async def request_release_manifest_update(
        target_workspace_id: str,
        artifact_names: list[str],
        expected_revision: int,
        expected_manifest_hash: str,
        idempotency_key: str,
        ttl_seconds: int = 3600,
    ) -> str:
        """Park a pending manifest update. A full-session human must confirm
        the exact payload/hash; this call never appends a revision."""
        _, client = await client_factory()
        action = {
            "kind": "release_manifest_update",
            "artifact_names": artifact_names,
            "expected_revision": expected_revision,
            "expected_manifest_hash": expected_manifest_hash,
        }
        return await _post_action(client, target_workspace_id, action, idempotency_key, ttl_seconds)

    @mcp.tool(structured_output=False)
    async def request_release_package_create(
        target_workspace_id: str,
        expected_release_manifest_revision: int,
        expected_release_manifest_hash: str,
        idempotency_key: str,
        job_ids: list[str] | None = None,
        job_filter: dict[str, Any] | None = None,
        exclude_ids: list[str] | None = None,
        ttl_seconds: int = 3600,
    ) -> str:
        """Park a pending immutable-package creation with exactly one job
        selection form. No package, operation or S3 write occurs here."""
        _, client = await client_factory()
        action: dict[str, Any] = {
            "kind": "release_package_create",
            "expected_release_manifest_revision": expected_release_manifest_revision,
            "expected_release_manifest_hash": expected_release_manifest_hash,
            "exclude_ids": exclude_ids or [],
        }
        if job_ids is not None:
            action["job_ids"] = job_ids
        if job_filter is not None:
            action["filter"] = job_filter
        return await _post_action(client, target_workspace_id, action, idempotency_key, ttl_seconds)

    @mcp.tool(structured_output=False)
    async def request_package_share(
        target_workspace_id: str,
        source_workspace_id: str,
        source_package_id: int,
        expected_package_manifest_hash: str,
        idempotency_key: str,
        ttl_seconds: int = 3600,
    ) -> str:
        """Park a Share request requiring current source viewer and target
        editor. Confirmation performs the copy; this call has no S3 effects."""
        _, client = await client_factory()
        action = {
            "kind": "package_share_create",
            "source_workspace_id": source_workspace_id,
            "source_package_id": source_package_id,
            "expected_package_manifest_hash": expected_package_manifest_hash,
        }
        return await _post_action(client, target_workspace_id, action, idempotency_key, ttl_seconds)

    @mcp.tool(structured_output=False)
    async def request_run_create(
        target_workspace_id: str,
        items: list[dict[str, Any]],
        idempotency_key: str,
        mode: str | None = None,
        ttl_seconds: int = 3600,
    ) -> str:
        """Park run creation. Only full-session confirmation may create a run;
        for expansion workflows that first confirmation starts planning only."""
        _, client = await client_factory()
        action: dict[str, Any] = {"kind": "run_create", "items": items}
        if mode is not None:
            action["mode"] = mode
        return await _post_action(client, target_workspace_id, action, idempotency_key, ttl_seconds)

    @mcp.tool(structured_output=False)
    async def request_run_expansion_resume(
        target_workspace_id: str,
        run_id: str,
        planning_content_hash: str,
        items_total: int,
        idempotency_key: str,
        ttl_seconds: int = 3600,
    ) -> str:
        """Park the SECOND expansion gate, bound to the exact planning artifact
        hash and items_total returned by the completed planning state."""
        _, client = await client_factory()
        action = {
            "kind": "run_expansion_resume",
            "run_id": run_id,
            "planning_content_hash": planning_content_hash,
            "items_total": items_total,
        }
        return await _post_action(client, target_workspace_id, action, idempotency_key, ttl_seconds)

    @mcp.tool(structured_output=False)
    async def request_node_code_publish(
        target_workspace_id: str,
        node_key: str,
        expected_draft_hash: str,
        expected_capability: str,
        idempotency_key: str,
        ttl_seconds: int = 3600,
    ) -> str:
        """Park a code-node draft publish request bound to its exact draft hash
        and capability. Only full-session owner confirmation can publish."""
        _, client = await client_factory()
        action = {
            "kind": "node_code_publish",
            "node_key": node_key,
            "expected_draft_hash": expected_draft_hash,
            "expected_capability": expected_capability,
        }
        return await _post_action(client, target_workspace_id, action, idempotency_key, ttl_seconds)

    @mcp.tool(structured_output=False)
    async def get_target_action_request(target_workspace_id: str, request_id: str) -> str:
        """Read the caller's own action request and allowlisted result receipt.
        Confirmation and cancellation remain full-session-only outside MCP."""
        _, client = await client_factory()
        path = f"{_target(target_workspace_id)}/action-requests/{quote(request_id, safe='')}"
        return await client.call("GET", path)
