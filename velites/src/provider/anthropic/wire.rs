//! Anthropic Messages request-wire serialization, including tool_result images.

use serde_json::{json, Value};

use super::super::ProviderError;
use crate::events::{ContentBlock, Message, Role};

pub(super) fn wire_messages(messages: &[Message]) -> Result<Vec<Value>, ProviderError> {
    let mut wire = Vec::new();
    let mut index = 0;
    while index < messages.len() {
        super::super::media::ensure_no_misplaced_image(&messages[index])?;
        if messages[index].role == Role::ToolResult {
            let mut content = Vec::new();
            while index < messages.len() && messages[index].role == Role::ToolResult {
                content.push(tool_result_block(&messages[index])?);
                index += 1;
            }
            wire.push(json!({"role": "user", "content": content}));
            continue;
        }
        wire.push(wire_message(&messages[index])?);
        index += 1;
    }
    Ok(wire)
}

fn tool_result_block(message: &Message) -> Result<Value, ProviderError> {
    let text = joined_text(message);
    let has_image = message.content.iter().any(ContentBlock::is_image);
    let content = if has_image {
        let mut blocks = Vec::new();
        if !text.is_empty() {
            blocks.push(json!({"type": "text", "text": text}));
        }
        for block in message.content.iter().filter(|block| block.is_image()) {
            let (media_type, encoded) = super::super::media::encode_image(block)?;
            blocks.push(json!({
                "type": "image",
                "source": {"type": "base64", "media_type": media_type, "data": encoded}
            }));
        }
        Value::Array(blocks)
    } else {
        // Keep the long-standing text-only tool_result shape unchanged.
        Value::String(text)
    };
    Ok(json!({
        "type": "tool_result",
        "tool_use_id": message.tool_call_id.as_deref().unwrap_or(""),
        "content": content,
        "is_error": message.is_error.unwrap_or(false),
    }))
}

pub(super) fn wire_message(message: &Message) -> Result<Value, ProviderError> {
    super::super::media::ensure_no_misplaced_image(message)?;
    Ok(match message.role {
        Role::User => json!({"role": "user", "content": joined_text(message)}),
        Role::ToolResult => json!({"role": "user", "content": [tool_result_block(message)?]}),
        Role::Assistant => {
            let mut content = Vec::new();
            if let Some(blocks) = message
                .provider_data
                .as_ref()
                .and_then(|data| data.get("anthropicThinkingBlocks"))
                .and_then(Value::as_array)
            {
                content.extend(blocks.iter().cloned());
            }
            let text = joined_text(message);
            if !text.is_empty() {
                content.push(json!({"type": "text", "text": text}));
            }
            for block in &message.content {
                if let ContentBlock::ToolCall {
                    id,
                    name,
                    arguments,
                } = block
                {
                    content.push(json!({
                        "type": "tool_use",
                        "id": id,
                        "name": name,
                        "input": arguments,
                    }));
                }
            }
            json!({"role": "assistant", "content": content})
        }
    })
}

fn joined_text(message: &Message) -> String {
    message
        .content
        .iter()
        .filter_map(|block| match block {
            ContentBlock::Text { text } => Some(text.as_str()),
            _ => None,
        })
        .collect::<Vec<_>>()
        .join("\n")
}
