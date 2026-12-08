//! Shared multimodal request guards and process-private image encoding.
//! Base64 exists only inside a provider request body; event/session serializers
//! never call this module.

use base64::Engine;
use serde_json::Value;

use super::{CompletionRequest, ProviderError};
use crate::events::{ContentBlock, Message};
use crate::tools::read_media::{encoded_len, MAX_IMAGE_BASE64_BYTES, MAX_IMAGE_BYTES};

pub(crate) const MAX_IMAGE_REQUEST_BODY_BYTES: usize = 32 * 1024 * 1024;

pub(crate) fn contains_image(messages: &[Message]) -> bool {
    messages
        .iter()
        .any(|message| message.content.iter().any(ContentBlock::is_image))
}

pub(crate) fn ensure_image_capability(
    req: &CompletionRequest<'_>,
    provider: &str,
    supported: bool,
) -> Result<(), ProviderError> {
    let read_media_selected = req.tools.iter().any(|tool| tool.name == "read_media");
    if supported || (!read_media_selected && !contains_image(req.messages)) {
        return Ok(());
    }
    Err(ProviderError::Call(format!(
        "model {provider}/{} does not declare the `image-input` capability required by `read_media` or image history; remove `read_media`, or declare capabilities: [\"image-input\"] on this models.json entry only after verifying real multimodal support",
        req.model
    )))
}

pub(crate) fn ensure_no_misplaced_image(message: &Message) -> Result<(), ProviderError> {
    if message.role != crate::events::Role::ToolResult
        && contains_image(std::slice::from_ref(message))
    {
        return Err(ProviderError::Call(
            "image blocks are supported only in read_media tool results, not user/assistant messages".into(),
        ));
    }
    Ok(())
}

pub(crate) fn encode_image(block: &ContentBlock) -> Result<(&str, String), ProviderError> {
    let ContentBlock::Image {
        media_type,
        byte_size,
        bytes,
        path,
        ..
    } = block
    else {
        return Err(ProviderError::Call(
            "internal image encoder received a non-image content block".into(),
        ));
    };
    if media_type != "image/png" && media_type != "image/jpeg" {
        return Err(ProviderError::Call(format!(
            "image at {path} has unsupported media type {media_type}"
        )));
    }
    let bytes = bytes.as_ref().ok_or_else(|| {
        ProviderError::Call(format!(
            "image at {path} has metadata but no process-private bytes; serialized image metadata cannot be resumed into a provider request"
        ))
    })?;
    let bytes = bytes.0.as_ref();
    if *byte_size != bytes.len() as u64 {
        return Err(ProviderError::Call(format!(
            "image at {path} has inconsistent byteSize metadata"
        )));
    }
    if bytes.len() as u64 > MAX_IMAGE_BYTES
        || encoded_len(bytes.len() as u64) > MAX_IMAGE_BASE64_BYTES
    {
        return Err(ProviderError::Call(format!(
            "image at {path} exceeds the per-image original/Base64 request limits"
        )));
    }
    Ok((
        media_type,
        base64::engine::general_purpose::STANDARD.encode(bytes),
    ))
}

pub(crate) fn serialize_request_body(
    body: &Value,
    contains_image: bool,
) -> Result<Vec<u8>, ProviderError> {
    let encoded = serde_json::to_vec(body)
        .map_err(|err| ProviderError::Call(format!("request body serialization failed: {err}")))?;
    // Preserve historical behavior for text-only agents. The additional body
    // cap applies only once a real image enters the request history.
    if contains_image && encoded.len() > MAX_IMAGE_REQUEST_BODY_BYTES {
        return Err(ProviderError::Call(format!(
            "multimodal provider request body is {} bytes, over the {MAX_IMAGE_REQUEST_BODY_BYTES}-byte limit; reduce image count/size or conversation text (no automatic resizing)",
            encoded.len()
        )));
    }
    Ok(encoded)
}
