"""MCP 工具 → 真实路由表的契约测试（防止 stub 对 stub 漂移）。

tests/mcp_server/test_tools.py 用假 HTTP 层验证转发语义；这里把每个 MCP 工具
实际发出的 (method, path) 与工具面真实路由表（home、context、job 与
cross-workspace router）做双向比对：工具参数一律填 "{参数名}" 占位，
记录到的 path 即路由模板本身，任何一边改名/改路径都会在这里炸出来。
"""

from __future__ import annotations

import asyncio
import re
from urllib.parse import unquote

import pytest

from server.app.mcp_server.config import McpServerConfig
from server.app.mcp_server.server import create_mcp_server
from server.app.routes.studio_agent_action_requests import (
    create_studio_agent_action_requests_router,
)
from server.app.routes.studio_agent_context import create_studio_agent_context_router
from server.app.routes.studio_agent_cross_workspace_tools import (
    create_studio_agent_cross_workspace_tools_router,
)
from server.app.routes.studio_agent_job_tools import create_studio_agent_job_tools_router
from server.app.routes.studio_agent_tools import create_studio_agent_tools_router
from server.app.settings import Settings

pytestmark = pytest.mark.no_db

_CONFIG = McpServerConfig(
    api_base="http://backend.test:9000", token="scoped-token-1", session_id="{session_id}"
)
_ROUTE_METHODS = {"GET", "POST", "PUT", "DELETE", "PATCH"}


class _FakeResponse:
    status_code = 200
    text = "{}"


def test_mcp_tools_match_the_real_tool_router(monkeypatch, tmp_path) -> None:
    calls: list[dict] = []

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, method, url, json=None, headers=None):  # noqa: A002
            calls.append({"method": method, "url": url})
            return _FakeResponse()

    monkeypatch.setattr("server.app.mcp_server.tool_client.httpx.AsyncClient", FakeAsyncClient)
    server = create_mcp_server(_CONFIG)

    tools = asyncio.run(server.list_tools())
    # 工具面清单变化时同步这里与工具文档（docs/studio-agent-mcp.md）。
    # get_authoring_guide / get_preview_guide 是本地静态工具（不发 HTTP），
    # 不影响下方 recorded == table 的路由比对。
    assert len(tools) == 54
    for tool in tools:
        schema = tool.inputSchema
        args = {}
        for name, prop in (schema.get("properties") or {}).items():
            if name not in (schema.get("required") or []):
                continue
            # "{参数名}" 占位只用于字符串参数（让记录的 path 即路由模板）；
            # 非字符串参数给类型合法的空值（不影响 method+path 比对）。
            if prop.get("type") in (None, "string"):
                args[name] = f"{{{name}}}"
            elif prop.get("type") == "integer":
                args[name] = 1
            else:
                args[name] = []
        # Path-based authoring makes the inline branch optional in JSON Schema;
        # the tool still requires one branch. Exercise inline without disk I/O.
        if tool.name == "save_node_code_draft":
            args["code"] = "def run(ctx): pass"
        elif tool.name == "save_preview_panel_draft":
            args["html"] = "<html></html>"
        elif tool.name in ("save_skill_version", "save_shared_materials"):
            args["files"] = []
        elif tool.name == "save_workflow_draft":
            # base_generation is int-typed (#1226): the [] placeholder is for
            # array params; an int param needs an int.
            args["base_generation"] = 0
        asyncio.run(server.call_tool(tool.name, args))

    settings = Settings(
        root_dir=tmp_path,
        data_dir=tmp_path,
        videos_dir=tmp_path,
        logs_dir=tmp_path,
        packages_dir=tmp_path,
        jobs_dir=tmp_path,
        config={},
    )
    router = create_studio_agent_tools_router(None, settings)  # 枚举路由不触 DB
    # #211 Phase 2：workflows/{workflow_key} 路径段已退役为 deprecated 别名，
    # MCP 工具只打无段路径——比对时把别名从路由表里滤掉。
    _RETIRED_ALIAS = "/workflows/{workflow_key}/nodes/"
    table = {
        # `{param:path}` 转换器归一化为 `{param}`：工具侧占位不含转换器后缀。
        (
            method,
            re.sub(r"\{(\w+):\w+\}", r"{\1}", route.path).replace("{package_id}", "1"),
        )
        for router_ in (
            router,
            create_studio_agent_context_router(None),
            # #329 job 观测工具组：只读端点，枚举同样不触 DB。
            create_studio_agent_job_tools_router(None, settings),
            create_studio_agent_cross_workspace_tools_router(None, settings),
            create_studio_agent_action_requests_router(None, settings, None),
        )
        for route in router_.routes
        for method in (route.methods or set()) & _ROUTE_METHODS
        if _RETIRED_ALIAS not in route.path and route.path.startswith("/studio-agent/tools/")
    }

    recorded = {
        # unquote：skill 工具对 skill_key 段做 URL 编码，占位符 `{param}` 在
        # 记录里以 %7Bparam%7D 出现，解码后与路由模板逐字对齐。
        # split("?")：查询串（job 观测工具的必填 query 参数，如 job_id）不是
        # 路由模板的一部分，剥离后再比对。
        (
            call["method"],
            unquote(call["url"].removeprefix(_CONFIG.api_base).removeprefix("/api")).split("?", 1)[
                0
            ],
        )
        for call in calls
    }
    assert recorded == table
