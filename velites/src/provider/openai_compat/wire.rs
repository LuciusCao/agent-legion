//! OpenAI-compatible request messages and tool specifications.

use serde_json::{json, Map, Value};

use super::super::{ProviderError, ToolSpec};
use crate::events::{ContentBlock, Message, Role};

/// Convert a velites message into the OpenAI wire shape.
pub(super) fn wire_message(message: &Message) -> Value {
    match message.role {
        Role::User => json!({
            "role": "user",
            "content": joined_text(message),
        }),
        Role::Assistant => {
            let mut wire = Map::new();
            wire.insert("role".into(), json!("assistant"));
            let text = joined_text(message);
            let tool_calls: Vec<Value> = message
                .content
                .iter()
                .filter_map(|block| match block {
                    ContentBlock::ToolCall {
                        id,
                        name,
                        arguments,
                    } => Some(json!({
                        "id": id,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": arguments.to_string(),
                        },
                    })),
                    _ => None,
                })
                .collect();
            if text.is_empty() {
                // `content: null` is only safe alongside tool_calls: the
                // gateway instantly kills the SSE stream for tool-call-less
                // null content. Thinking-only messages degrade to "".
                if tool_calls.is_empty() {
                    wire.insert("content".into(), json!(""));
                } else {
                    wire.insert("content".into(), Value::Null);
                }
            } else {
                wire.insert("content".into(), json!(text));
            }
            // Thinking blocks are not sent back: OpenAI-compatible endpoints
            // treat reasoning as ephemeral per-turn state.
            if !tool_calls.is_empty() {
                wire.insert("tool_calls".into(), Value::Array(tool_calls));
            }
            Value::Object(wire)
        }
        Role::ToolResult => {
            let text = joined_text(message);
            let content = if message.is_error == Some(true) {
                if text.is_empty() {
                    "[ERROR]".into()
                } else {
                    format!("[ERROR] {text}")
                }
            } else {
                text
            };
            json!({
                "role": "tool",
                "tool_call_id": message.tool_call_id.as_deref().unwrap_or_default(),
                "content": content,
            })
        }
    }
}

/// Serialize history while preserving OpenAI's tool-call protocol: every
/// `role=tool` remains textual and the whole tool-result group stays together.
/// Images follow that group in one synthetic user message, ordered by their
/// originating tool calls and preceded by an explicit association block.
pub(super) fn wire_messages(messages: &[Message]) -> Result<Vec<Value>, ProviderError> {
    let mut wire = Vec::new();
    let mut index = 0;
    while index < messages.len() {
        super::super::media::ensure_no_misplaced_image(&messages[index])?;
        if messages[index].role != Role::ToolResult {
            wire.push(wire_message(&messages[index]));
            index += 1;
            continue;
        }

        let mut image_content = Vec::new();
        while index < messages.len() && messages[index].role == Role::ToolResult {
            let message = &messages[index];
            wire.push(wire_message(message));
            for block in &message.content {
                if !block.is_image() {
                    continue;
                }
                let ContentBlock::Image {
                    media_type,
                    byte_size,
                    sha256,
                    path,
                    ..
                } = block
                else {
                    unreachable!("is_image filtered")
                };
                let (encoded_type, encoded) = super::super::media::encode_image(block)?;
                debug_assert_eq!(media_type, encoded_type);
                image_content.push(json!({
                    "type": "text",
                    "text": format!(
                        "Image from tool call {} (`{}`), path {}, media type {}, {} original bytes, sha256 {}.",
                        message.tool_call_id.as_deref().unwrap_or_default(),
                        message.tool_name.as_deref().unwrap_or("read_media"),
                        path,
                        media_type,
                        byte_size,
                        sha256,
                    )
                }));
                image_content.push(json!({
                    "type": "image_url",
                    "image_url": {"url": format!("data:{encoded_type};base64,{encoded}")}
                }));
            }
            index += 1;
        }
        if !image_content.is_empty() {
            wire.push(json!({"role": "user", "content": image_content}));
        }
    }
    Ok(wire)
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

pub(super) fn wire_tool(spec: &ToolSpec) -> Value {
    json!({
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters,
        },
    })
}
