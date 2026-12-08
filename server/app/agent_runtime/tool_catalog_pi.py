"""Pi 外部 runtime 的已验证静态三件套（无自描述通道）。"""

from __future__ import annotations

from server.app.agent_runtime.adapter import ToolCatalogEntry

PI_TOOL_CATALOG: tuple[ToolCatalogEntry, ...] = (
    ToolCatalogEntry(name="read", tier="default"),
    ToolCatalogEntry(name="write", tier="default"),
    ToolCatalogEntry(name="bash", tier="default"),
)
