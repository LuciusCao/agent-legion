"""Shared selection projections over runtime tool catalog entries."""

from __future__ import annotations

from server.app.agent_runtime.adapter import ToolCatalogEntry


def selectable_tool_names(entries: tuple[ToolCatalogEntry, ...]) -> frozenset[str]:
    """用户可选集：forced 档排除（dispatch 与 Studio 勾选面共用）。"""
    return frozenset(entry.name for entry in entries if entry.selectable)


def default_tool_names(entries: tuple[ToolCatalogEntry, ...]) -> tuple[str, ...]:
    """默认集（tier=default，声明顺序）：Agent 定义缺省 tools 的预选来源。"""
    return tuple(entry.name for entry in entries if entry.tier == "default")
