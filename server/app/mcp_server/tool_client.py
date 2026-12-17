"""Authenticated HTTP client for the studio-agent tool surface.

One ``call`` per backend endpoint; non-2xx responses come back as
``HTTP <code>: <body>`` text and network errors as ``request failed: ...``
instead of raising, so a failed call never crashes the MCP session. Tool calls
use the default ``api_prefix``; the member local-staging guard uses ``/api``
for its fresh ``/auth/me`` identity check.

The client is fully async (httpx). The in-app HTTP transport executes tools
on the uvicorn event loop, and the loopback target's sync route handlers run
on the SAME shared anyio worker pool — offloading the loopback call to that
pool (``anyio.to_thread``) would let concurrent tool calls occupy every
worker thread while the handlers they wait on can never start: a thread-pool
deadlock under concurrency, only unwound by the 30s timeout.
"""

from __future__ import annotations

from typing import Any

import httpx

from server.app.mcp_server.config import SESSION_ID_HEADER, McpServerConfig
from server.app.mcp_server.target_audit import (
    record_target_request_failed,
    record_target_rest_result,
)

REQUEST_TIMEOUT_SECONDS = 30
# sync_shared_materials (#673, codex P1 on #674): a propagation batch is
# per-skill git saves (each up to GIT_TIMEOUT/GIT_EDIT_TIMEOUT) PLUS repo
# lock waits — the flat 30s would report "request failed" while the
# backend thread keeps writing. 300s covers multi-skill batches with
# lock contention; making it a resumable async task is a bigger design,
# deferred until long batches actually show up.
SYNC_PROPAGATE_TIMEOUT_SECONDS = 300
_TOOLS_PATH = "/api/studio-agent/tools"


class ToolClient:
    """Bearer-token client forwarding tool calls to a running backend."""

    def __init__(self, config: McpServerConfig):
        self._api_base = config.api_base
        self._headers = {
            "Authorization": f"Bearer {config.token}",
            "Content-Type": "application/json",
        }
        # #1123: forward the chat-session binding so the save routes can pin
        # a synthetic draft_saved timeline event to this session (the card
        # data source for subagent saves, which kimi never reports as ACP
        # tool_call updates). Attribution hint only — the route re-verifies
        # the session against the workspace before writing.
        if config.session_id:
            self._headers[SESSION_ID_HEADER] = config.session_id

    async def call(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
        api_prefix: str = _TOOLS_PATH,
    ) -> str:
        try:
            # trust_env=False: the loopback target is this backend itself, so
            # HTTP(S)_PROXY/ALL_PROXY must never apply — a socks ALL_PROXY
            # without socksio installed otherwise breaks every tool call.
            async with httpx.AsyncClient(
                timeout=timeout or REQUEST_TIMEOUT_SECONDS, trust_env=False
            ) as http:
                response = await http.request(
                    method,
                    f"{self._api_base}{api_prefix}{path}",
                    json=body,
                    headers=self._headers,
                )
        except httpx.HTTPError as exc:
            record_target_request_failed()
            return f"request failed: {exc}"
        record_target_rest_result(response.status_code)
        if 200 <= response.status_code < 300:
            return response.text
        return f"HTTP {response.status_code}: {response.text}"
