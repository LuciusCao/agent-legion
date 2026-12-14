"""velites read 静态目录项；与 `velites tools list --json` 逐字对齐。"""

from __future__ import annotations

from server.app.agent_runtime.adapter import ToolCatalogEntry

READ_TOOL_CATALOG_ENTRY = ToolCatalogEntry(
    name="read",
    tier="default",
    description=(
        "Read a UTF-8 text file inside the working directory or an enabled "
        "skill directory (read-only). Optional 1-based `offset` and `limit` "
        "select a line range. Output is truncated to the first 2000 lines "
        "or 50KB (whichever is hit first). Files over 4MB fail outright — "
        "offset/limit paging only works within the 4MB limit; for larger "
        "files read them in chunks via bash (e.g. `sed -n '1,2000p' file`)."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "File path, relative to the working directory.",
            },
            "offset": {
                "type": "integer",
                "description": "1-based first line to read (default 1).",
            },
            "limit": {
                "type": "integer",
                "description": "Maximum number of lines to read (default all).",
            },
        },
        "required": ["path"],
    },
)
