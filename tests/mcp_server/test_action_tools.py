"""Forwarding contracts for release/run action-request MCP tools."""

from __future__ import annotations

import asyncio
import json

import pytest

from server.app.mcp_server.config import McpServerConfig
from server.app.mcp_server.server import create_mcp_server

pytestmark = pytest.mark.no_db

_CONFIG = McpServerConfig(api_base="http://backend.test:9000", token="scoped-token-1")


class _FakeResponse:
    status_code = 200
    text = json.dumps({"echo": True})


@pytest.fixture
def recorded(monkeypatch):
    calls: list[dict] = []

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            self._timeout = kwargs.get("timeout")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, method, url, json=None, headers=None):  # noqa: A002
            calls.append(
                {
                    "method": method,
                    "url": url,
                    "json": json,
                    "headers": headers,
                    "timeout": self._timeout,
                }
            )
            return _FakeResponse()

    monkeypatch.setattr("server.app.mcp_server.tool_client.httpx.AsyncClient", FakeAsyncClient)
    return create_mcp_server(_CONFIG), calls


def _run_tool(server, name: str, args: dict) -> str:
    blocks = asyncio.run(server.call_tool(name, args))
    return "".join(block.text for block in blocks if block.type == "text")


def test_list_target_release_packages_forwards_bounded_limit(recorded) -> None:
    server, calls = recorded

    _run_tool(
        server,
        "list_target_release_packages",
        {"target_workspace_id": "source-ws", "limit": 25},
    )

    assert calls == [
        {
            "method": "GET",
            "url": f"{_CONFIG.api_base}/api/studio-agent/tools/target-workspaces/source-ws/packages?limit=25",
            "json": None,
            "headers": {
                "Authorization": "Bearer scoped-token-1",
                "Content-Type": "application/json",
            },
            "timeout": 30,
        }
    ]


@pytest.mark.parametrize(
    ("tool_name", "args", "action"),
    [
        (
            "request_release_manifest_update",
            {
                "artifact_names": ["result.json"],
                "expected_revision": 2,
                "expected_manifest_hash": "a" * 64,
            },
            {
                "kind": "release_manifest_update",
                "artifact_names": ["result.json"],
                "expected_revision": 2,
                "expected_manifest_hash": "a" * 64,
            },
        ),
        (
            "request_release_package_create",
            {
                "job_filter": {"status": "completed"},
                "exclude_ids": ["job-x"],
                "expected_release_manifest_revision": 3,
                "expected_release_manifest_hash": "b" * 64,
            },
            {
                "kind": "release_package_create",
                "filter": {"status": "completed"},
                "exclude_ids": ["job-x"],
                "expected_release_manifest_revision": 3,
                "expected_release_manifest_hash": "b" * 64,
            },
        ),
        (
            "request_package_share",
            {
                "source_workspace_id": "source-ws",
                "source_package_id": 7,
                "expected_package_manifest_hash": "c" * 64,
            },
            {
                "kind": "package_share_create",
                "source_workspace_id": "source-ws",
                "source_package_id": 7,
                "expected_package_manifest_hash": "c" * 64,
            },
        ),
        (
            "request_run_create",
            {"items": [{"type": "material", "material_id": "m-1"}], "mode": "sync"},
            {
                "kind": "run_create",
                "items": [{"type": "material", "material_id": "m-1"}],
                "mode": "sync",
            },
        ),
        (
            "request_run_expansion_resume",
            {"run_id": "run-1", "planning_content_hash": "d" * 64, "items_total": 4},
            {
                "kind": "run_expansion_resume",
                "run_id": "run-1",
                "planning_content_hash": "d" * 64,
                "items_total": 4,
            },
        ),
        (
            "request_node_code_publish",
            {
                "node_key": "n",
                "expected_draft_hash": "e" * 64,
                "expected_capability": "",
            },
            {
                "kind": "node_code_publish",
                "node_key": "n",
                "expected_draft_hash": "e" * 64,
                "expected_capability": "",
            },
        ),
        (
            "request_workflow_draft_save",
            {"definition_yaml": "key: flow", "expected_base_generation": 7},
            {
                "kind": "workflow_draft_save",
                "definition_yaml": "key: flow",
                "expected_base_generation": 7,
            },
        ),
        (
            "request_node_code_draft_save",
            {"node_key": "n", "code": "def run(ctx): pass", "expected_draft_hash": None},
            {
                "kind": "node_code_draft_save",
                "node_key": "n",
                "code": "def run(ctx): pass",
                "expected_draft_hash": None,
            },
        ),
        (
            "request_node_prompt_save",
            {"node_key": "n", "prompt": "p", "expected_base_generation": 8},
            {
                "kind": "node_prompt_save",
                "node_key": "n",
                "prompt": "p",
                "expected_base_generation": 8,
            },
        ),
        (
            "request_skill_version_save",
            {
                "skill_key": "target-ws/skill",
                "files": [{"path": "SKILL.md", "content": "# S"}],
                "new_tag": "v2",
                "message": "m",
                "expected_head": "e" * 40,
            },
            {
                "kind": "skill_version_save",
                "skill_key": "target-ws/skill",
                "files": [{"path": "SKILL.md", "content": "# S"}],
                "new_tag": "v2",
                "message": "m",
                "expected_head": "e" * 40,
            },
        ),
        (
            "request_shared_materials_save",
            {
                "files": [{"path": "map.json", "content": "{}"}],
                "expected_snapshot_hash": "f" * 64,
                "expected_snapshot_generation": 4,
            },
            {
                "kind": "shared_materials_save",
                "files": [{"path": "map.json", "content": "{}"}],
                "expected_snapshot_hash": "f" * 64,
                "expected_snapshot_generation": 4,
            },
        ),
    ],
)
def test_action_request_tools_forward_strict_action_payloads(
    recorded, tool_name, args, action
) -> None:
    server, calls = recorded
    _run_tool(
        server,
        tool_name,
        {"target_workspace_id": "target-ws", "idempotency_key": "idem-1", **args},
    )
    assert calls == [
        {
            "method": "POST",
            "url": f"{_CONFIG.api_base}/api/studio-agent/tools/target-workspaces/target-ws/action-requests",
            "json": {"action": action, "idempotency_key": "idem-1", "ttl_seconds": 3600},
            "headers": {
                "Authorization": "Bearer scoped-token-1",
                "Content-Type": "application/json",
            },
            "timeout": 30,
        }
    ]
