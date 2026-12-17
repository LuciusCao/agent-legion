"""Protocol-level test for the studio-agent MCP server.

Spawns ``python -m server.app.mcp_server`` over stdio like a real MCP host
would, pointed at a local stub HTTP backend (no platform database involved):
handshake, tools/list discovers the 64 tools, and a tools/call round-trip
proves the scoped token reaches the backend and the response comes back as
text. A second spawn without a session binding lists 62 tools (#660: the two
session-bound tools only register when a chat session is bound).
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

pytestmark = pytest.mark.no_db

REPO_ROOT = Path(__file__).resolve().parents[2]
_TOKEN = "proto-test-token"


class _StubHandler(BaseHTTPRequestHandler):
    """Minimal stand-in for the /api/studio-agent/tools/* surface."""

    def _reply(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self) -> None:
        if self.headers.get("authorization") != f"Bearer {_TOKEN}":
            self._reply(401, {"detail": "Not authenticated"})
            return
        if self.path.endswith("/workspaces/ws-1/workflow/active"):
            self._reply(
                200,
                {"state": "active", "workflow_key": "demo_workflow", "revision": None},
            )
            return
        if self.path == "/api/studio-agent/tools/chat-sessions/sess-1/context":
            self._reply(200, {"workspace_id": "ws-1", "selected_node_key": "node-a"})
            return
        if self.path.endswith("/workflow/validate"):
            self._reply(200, {"valid": True, "errors": []})
            return
        self._reply(404, {"detail": "unknown"})

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle

    def log_message(self, *args) -> None:  # keep test output clean
        del args


@pytest.fixture
def stub_backend():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    thread.join(timeout=5)


def test_mcp_stdio_handshake_and_tool_call(stub_backend: str) -> None:
    async def run() -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "server.app.mcp_server"],
            env={
                "AGENT_LEGION_MCP_API_BASE": stub_backend,
                "AGENT_LEGION_STUDIO_AGENT_TOKEN": _TOKEN,
                "AGENT_LEGION_MCP_SESSION_ID": "sess-1",
            },
            cwd=REPO_ROOT,
        )
        async with (
            stdio_client(params) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()

            tools = await session.list_tools()
            names = sorted(tool.name for tool in tools.tools)
            assert names == [
                "compare_jobs",
                "compare_target_jobs",
                "compare_workflow",
                "create_skill",
                "get_active_workflow",
                "get_agent_definitions",
                "get_agent_runtimes",
                "get_authoring_guide",
                "get_job_context",
                "get_job_detail",
                "get_node_code",
                "get_node_logs",
                "get_node_prompt",
                "get_preview_context",
                "get_preview_guide",
                "get_preview_panel",
                "get_publish_request_status",
                "get_runtime_models",
                "get_shared_materials",
                "get_skill",
                "get_studio_context",
                "get_target_action_request",
                "get_target_active_workflow",
                "get_target_job_detail",
                "get_target_job_input_sources",
                "get_target_node_code",
                "get_target_node_logs",
                "get_target_release_manifest",
                "get_target_release_package",
                "get_target_shared_materials",
                "get_target_skill",
                "get_target_workflow_draft",
                "get_workflow_draft",
                "list_accessible_workspaces",
                "list_jobs",
                "list_target_jobs",
                "list_target_release_manifest_revisions",
                "list_target_release_package_items",
                "list_target_release_package_jobs",
                "list_target_release_packages",
                "preview_target_run_expansion",
                "read_artifact",
                "read_target_artifact",
                "request_node_code_draft_save",
                "request_node_code_publish",
                "request_node_prompt_save",
                "request_package_share",
                "request_release_manifest_update",
                "request_release_package_create",
                "request_run_create",
                "request_run_expansion_resume",
                "request_shared_materials_save",
                "request_skill_version_save",
                "request_workflow_draft_save",
                "request_workflow_publish",
                "save_node_code_draft",
                "save_node_prompt",
                "save_preview_panel_draft",
                "save_shared_materials",
                "save_skill_version",
                "save_workflow_draft",
                "sync_shared_materials",
                "validate_skill",
                "validate_workflow",
            ]

            async def call_text(name: str, args: dict) -> str:
                result = await session.call_tool(name, args)
                return "".join(c.text for c in result.content if c.type == "text")

            active = json.loads(await call_text("get_active_workflow", {"workspace_id": "ws-1"}))
            assert active["workflow_key"] == "demo_workflow"

            validated = json.loads(
                await call_text(
                    "validate_workflow",
                    {"workspace_id": "ws-1", "definition_yaml": "key: x"},
                )
            )
            assert validated == {"valid": True, "errors": []}

            # Unknown stub path → non-2xx surfaces as text, session alive.
            missing = await call_text("get_active_workflow", {"workspace_id": "ws-x"})
            assert missing.startswith("HTTP 404: ")

            # The session-bound context tool resolves its session from env.
            context = json.loads(await call_text("get_studio_context", {}))
            assert context["workspace_id"] == "ws-1"
            assert context["selected_node_key"] == "node-a"

            # The authoring guide is served locally — the stub backend never
            # sees a request for it.
            guide = await call_text("get_authoring_guide", {})
            assert guide.startswith("# Agent Legion Workflow Authoring Guide")

    asyncio.run(asyncio.wait_for(run(), timeout=60))


def test_mcp_stdio_without_session_lists_62_tools(stub_backend: str) -> None:
    # #660 phase C: a static config without AGENT_LEGION_MCP_SESSION_ID never
    # registers the two session-bound tools (external self-service setups).
    async def run() -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "server.app.mcp_server"],
            env={
                "AGENT_LEGION_MCP_API_BASE": stub_backend,
                "AGENT_LEGION_STUDIO_AGENT_TOKEN": _TOKEN,
            },
            cwd=REPO_ROOT,
        )
        async with (
            stdio_client(params) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            assert len(names) == 62
            assert "get_studio_context" not in names
            assert "get_job_context" not in names

    asyncio.run(asyncio.wait_for(run(), timeout=60))
