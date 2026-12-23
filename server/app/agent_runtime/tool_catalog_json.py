"""velites json 静态目录项；与 `velites tools list --json` 逐字对齐。"""

from __future__ import annotations

from server.app.agent_runtime.adapter import ToolCatalogEntry

# #518/#1684：字段级读-改-写与单文件原子定向 patch；文件级沙箱、预算和
# compact tmp+rename 均由 velites 实现，Host 不复制执行语义。
JSON_TOOL_CATALOG_ENTRY = ToolCatalogEntry(
    name="json",
    tier="opt-in",
    description=(
        "Read or modify fields of a JSON file via JSON paths — the "
        "read-modify-write primitive for patching large JSON artifacts "
        "you produced. NEVER rewrite a whole JSON file (write tool) to "
        "change fields, and NEVER shell out to python for this. `get` "
        "returns the value at the path (null when absent). `set` writes "
        "any JSON value at the path and saves the file (compactly, "
        "atomically; the value is capped at the 4MB whole-file limit). "
        "`delete` removes the key/array element at the path. Paths: "
        "dotted keys and [index] segments, e.g. `steps[2].content` or "
        '`["a key.with.dots"].sub`; missing intermediate keys are an '
        "error for set/delete (no auto-create), and get reports null "
        "instead. `patch` applies 1..128 ordered set/shallow-merge "
        "operations to one file, with optional exact string-field array "
        "selectors and merge-only allowed_keys. Every operation and "
        "intermediate root keeps the same budgets; any error leaves the "
        "original bytes untouched, otherwise the whole batch is written "
        "compactly exactly once. After patch, use `json` with `op=get` "
        "on the affected local path to verify it; do not rewrite or read "
        "the whole document just for review."
    ),
    parameters={
        "type": "object",
        "properties": {
            "op": {
                "type": "string",
                "enum": ["get", "set", "delete", "patch"],
                "description": "Operation to perform.",
            },
            "path": {
                "type": "string",
                "description": "JSON file path, relative to the working directory.",
            },
            "query": {
                "type": "string",
                "description": (
                    "get/set/delete: JSON path to the field, e.g. `steps[2].content` "
                    'or `["a key"].sub` (max 512 chars).'
                ),
            },
            "value": {
                "description": (
                    "set: any JSON value to write at the path "
                    "(objects/arrays/strings/numbers/booleans/null). Pass "
                    'containers directly as JSON — value: ["1.5", '
                    '"2.5"] or {"k": 1} — never as a string holding '
                    'JSON text like "[\\"1.5\\", \\"2.5\\"]". A value '
                    "string that parses losslessly as a JSON array/object "
                    "(within a size gate) is parsed as that container "
                    "before writing; container text with lossy numbers, "
                    "duplicate object keys, or over the gate stays "
                    "literal, with a note saying so. To store "
                    "container-shaped text literally, wrap it in an object "
                    '(e.g. {"text": "..."}); rewriting the whole file with '
                    "the `write` tool is only a last resort."
                )
            },
            "operations": {
                "type": "array",
                "minItems": 1,
                "maxItems": 128,
                "description": (
                    "patch: ordered set/merge operations applied to one shadow tree. "
                    "Later operations see earlier successes; any failure aborts the single write."
                ),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "op": {
                            "type": "string",
                            "enum": ["set", "merge"],
                            "description": (
                                "set replaces the target; merge shallowly overlays top-level object keys."
                            ),
                        },
                        "query": {
                            "type": "string",
                            "description": (
                                "Target JSON path (max 512 chars). With selector, this path must "
                                "identify an array. Explicit $ selects the root for array selection "
                                "or object merge; set $ is rejected."
                            ),
                        },
                        "value": {
                            "description": (
                                "set: any JSON value, with the legacy lossless "
                                "double-encoded-container behavior. merge: a non-empty object; "
                                "nested values and arrays are replaced whole, null is stored normally."
                            )
                        },
                        "selector": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "key": {
                                    "type": "string",
                                    "description": "Direct object field to compare.",
                                },
                                "equals": {
                                    "type": "string",
                                    "description": (
                                        "Exact decoded string value; no normalization, trimming, "
                                        "case folding, or type coercion."
                                    ),
                                },
                            },
                            "required": ["key", "equals"],
                            "description": (
                                "Select exactly one array element whose direct field is a string "
                                "equal to equals. Zero or multiple matches fail; never picks the first."
                            ),
                        },
                    },
                    "required": ["op", "query", "value"],
                },
            },
            "allowed_keys": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "patch merge batches only: every merge key must be listed. Rejects mixed set "
                    "batches. A caller-side guard against accidental edits, not an authorization "
                    "policy; omit for unrestricted set/merge batches."
                ),
            },
        },
        "required": ["op", "path"],
    },
)
