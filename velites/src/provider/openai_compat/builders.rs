//! Chainable provider configuration and OpenAI-compatible request-body construction.

use serde_json::{json, Map, Value};

use super::wire::{wire_messages, wire_tool};
use super::{CompletionRequest, OpenAiCompatProvider, ProviderError};
use crate::events::RequestKind;

type BodyResult = Result<Value, ProviderError>;

impl OpenAiCompatProvider {
    pub(super) fn build_body(&self, req: &CompletionRequest, kind: RequestKind) -> BodyResult {
        let mut messages = Vec::new();
        if !req.system.is_empty() {
            messages.push(json!({"role": "system", "content": req.system}));
        }
        messages.extend(wire_messages(req.messages)?);

        let mut body = Map::new();
        body.insert("model".into(), json!(req.model));
        body.insert("messages".into(), Value::Array(messages));
        body.insert("stream".into(), json!(true));
        body.insert("stream_options".into(), json!({"include_usage": true}));
        if let Some(max_output_tokens) = self.max_output_tokens {
            let field = self.output_tokens_param.field_name();
            body.insert(field.into(), json!(max_output_tokens));
        }
        if !req.tools.is_empty() {
            body.insert(
                "tools".into(),
                Value::Array(req.tools.iter().map(wire_tool).collect()),
            );
        }
        if kind == RequestKind::ContextCompaction {
            body.insert("tool_choice".into(), json!("none"));
        }
        if let Some(thinking) = req.thinking {
            // Conservative default (see module docs): OpenAI-compatible
            // `reasoning_effort`, value passed through (`low`/`medium`/...).
            body.insert("reasoning_effort".into(), json!(thinking));
        }
        Ok(Value::Object(body))
    }
}
