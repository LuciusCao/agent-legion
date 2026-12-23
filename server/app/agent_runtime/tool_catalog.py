"""Runtime 工具目录数据（#476）：velites 静态镜像 + pi 静态登记。

velites 的目录与 ``velites tools list --json`` 输出全等——由
``tests/agent_runtime/test_runtime_tool_catalog.py`` 的跨二进制契约测试
钉住（binary 缺失时跳过对账、保留静态断言）。pi 是外部 runtime，无法动态
发现，按实测行为静态登记（#449 提议先实测再登记；pi 对未知工具名的容错
未承诺，这里只登记平台侧已验证过的三件套）。

同名工具交集不是契约：read/write/bash 在两个 runtime 都出现只是命名巧合，
参数 schema 与行为语义（截断、沙箱、超时）不保证一致——description /
parameters 必须随 runtime 走，不得借交集建立跨 runtime 统一语义。
"""

from __future__ import annotations

from server.app.agent_runtime.adapter import ToolCatalogEntry
from server.app.agent_runtime.tool_catalog_json import JSON_TOOL_CATALOG_ENTRY
from server.app.agent_runtime.tool_catalog_pi import PI_TOOL_CATALOG as PI_TOOL_CATALOG
from server.app.agent_runtime.tool_catalog_read import READ_TOOL_CATALOG_ENTRY
from server.app.agent_runtime.tool_catalog_read_media import READ_MEDIA_TOOL_CATALOG_ENTRY
from server.app.agent_runtime.tool_catalog_selection import (
    default_tool_names as default_tool_names,
)
from server.app.agent_runtime.tool_catalog_selection import (
    selectable_tool_names as selectable_tool_names,
)

# velites 工具目录：与 `velites tools list --json` 全等（tier/activation 语义
# 见 adapter.ToolCatalogEntry docstring）。validate 是 forced 档——退出契约门
# 由 --require-output 激活、与 --tools 无关，harness 在激活条件成立时自动
# 广告该工具（velites 侧联动，host 不重复实现）。
VELITES_TOOL_CATALOG: tuple[ToolCatalogEntry, ...] = (
    READ_TOOL_CATALOG_ENTRY,
    ToolCatalogEntry(
        name="write",
        tier="default",
        description=(
            "Write a file inside the working directory (atomic tmp+rename; "
            "parent directories are created)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "File path, relative to the working directory.",
                },
                "content": {"type": "string", "description": "Full file content."},
            },
            "required": ["path", "content"],
        },
    ),
    ToolCatalogEntry(
        name="bash",
        tier="default",
        description=(
            "Run a bash command in the working directory (env inherited). "
            "Output is truncated to the last 2000 lines or 50KB "
            "(whichever is hit first); if truncated, the full output is "
            "saved to a temp file (unless output capture hit the 4MB "
            "per-stream cap — then the head is kept, the tail is dropped, "
            "and nothing is saved: redirect to a file and read it in "
            "chunks with bash instead). On timeout the whole process group "
            "gets SIGTERM, then SIGKILL after a grace period. "
            "Full-disk scan commands (e.g. `find /`) are rejected; "
            "search within the working directory or a specific "
            "subdirectory, and use `command -v <name>` to locate "
            "executables (python/python3 are on PATH)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Command passed to `bash -c`.",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Timeout in seconds (default 120, max 3600).",
                },
            },
            "required": ["command"],
        },
    ),
    ToolCatalogEntry(
        name="uuid",
        tier="opt-in",
        description=(
            "Generate or validate UUIDs. NEVER hand-write UUIDs — models produce "
            "invalid ones; always mint them here. `generate` returns fresh random "
            "UUIDs: every call differs (replay included), so persist generated "
            "values into your output files instead of expecting reproducibility. "
            "`validate` fails on format, version, and variant problems (parseable "
            "but anomalous values like nil/max UUIDs fail as non-RFC4122 variants)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "op": {
                    "type": "string",
                    "enum": ["generate", "validate"],
                    "description": "Operation to perform.",
                },
                "count": {
                    "type": "integer",
                    "description": "generate: how many UUIDs to mint (default 1, max 100).",
                },
                "version": {
                    "type": "string",
                    "enum": ["v4", "v7"],
                    "description": (
                        "generate: UUID version — v4 random (default); v7 "
                        "time-ordered, friendlier for database keys."
                    ),
                },
                "values": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "validate: UUID strings to check (max 1000 entries, each "
                        "max 512 chars, no control characters)."
                    ),
                },
            },
            "required": ["op"],
        },
    ),
    JSON_TOOL_CATALOG_ENTRY,
    READ_MEDIA_TOOL_CATALOG_ENTRY,
    ToolCatalogEntry(
        name="validate",
        tier="forced",
        activation="--require-output",
        description=(
            "Check working-directory outputs against the skill's output contract "
            "(root contract.yaml; the deprecated ```yaml contract block still "
            "counts). No arguments. On failure returns a numbered violation list "
            "to fix; when no skill declares a contract, returns an informational "
            "error. Use it to self-check outputs mid-run before stopping."
        ),
        parameters={"type": "object", "properties": {}},
    ),
)
