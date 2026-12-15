"""velites read_media 静态目录项；与 tools/specs/read_media.rs 逐字对齐。"""

from __future__ import annotations

from server.app.agent_runtime.adapter import ToolCatalogEntry

READ_MEDIA_TOOL_CATALOG_ENTRY = ToolCatalogEntry(
    name="read_media",
    tier="opt-in",
    description=(
        "Read one local PNG or JPEG image from the working directory, an "
        "enabled skill/session read root, or the exact file root granted by "
        "--material and attach it as a real image for a vision-capable model. "
        "Accepts a single regular file only: URLs, data URIs, GIF/WebP, "
        "directories, FIFOs and batch paths are not supported. Limits: 5MiB "
        "original bytes, 8192x8192 dimensions, 16Mi pixels, with cumulative "
        "run budgets. No automatic resizing. The selected model must "
        "explicitly declare `image-input` capability."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": (
                    "One local PNG/JPEG path, relative to the working directory "
                    "or an enabled read root, or the exact --material file path."
                ),
            }
        },
        "required": ["path"],
    },
)
