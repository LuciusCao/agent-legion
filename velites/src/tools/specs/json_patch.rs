use serde_json::Value;

pub(super) fn properties() -> Value {
    serde_json::json!({
        "operations": {
            "type": "array",
            "minItems": 1,
            "maxItems": 128,
            "description": "patch: ordered set/merge operations applied to one shadow tree. Later operations see earlier successes; any failure aborts the single write.",
            "items": {
                "type": "object",
                "additionalProperties": false,
                "properties": {
                    "op": {"type": "string", "enum": ["set", "merge"], "description": "set replaces the target; merge shallowly overlays top-level object keys."},
                    "query": {"type": "string", "description": "Target JSON path (max 512 chars). With selector, this path must identify an array. Explicit $ selects the root for array selection or object merge; set $ is rejected."},
                    "value": {"description": "set: any JSON value, with the legacy lossless double-encoded-container behavior. merge: a non-empty object; nested values and arrays are replaced whole, null is stored normally."},
                    "selector": {
                        "type": "object",
                        "additionalProperties": false,
                        "properties": {
                            "key": {"type": "string", "description": "Direct object field to compare."},
                            "equals": {"type": "string", "description": "Exact decoded string value; no normalization, trimming, case folding, or type coercion."}
                        },
                        "required": ["key", "equals"],
                        "description": "Select exactly one array element whose direct field is a string equal to equals. Zero or multiple matches fail; never picks the first."
                    }
                },
                "required": ["op", "query", "value"]
            }
        },
        "allowed_keys": {
            "type": "array",
            "items": {"type": "string"},
            "description": "patch merge batches only: every merge key must be listed. Rejects mixed set batches. A caller-side guard against accidental edits, not an authorization policy; omit for unrestricted set/merge batches."
        }
    })
}
