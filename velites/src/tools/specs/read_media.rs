//! `read_media` provider specification; execution lives in `tools/read_media.rs`.

use serde_json::Value;

pub(super) fn spec() -> (&'static str, Value) {
    (
        "Read one local PNG or JPEG image from the working directory, an \
         enabled skill/session read root, or the exact file root granted by \
         --material and attach it as a real image for a vision-capable model. \
         Accepts a single regular file only: URLs, data URIs, GIF/WebP, \
         directories, FIFOs and batch paths are not supported. Limits: 5MiB \
         original bytes, 8192x8192 dimensions, 16Mi pixels, with cumulative \
         run budgets. No automatic resizing. The selected model must \
         explicitly declare `image-input` capability.",
        serde_json::json!({
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "One local PNG/JPEG path, relative to the working directory or an enabled read root, or the exact --material file path."}
            },
            "required": ["path"]
        }),
    )
}
