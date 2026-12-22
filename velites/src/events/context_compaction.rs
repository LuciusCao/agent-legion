//! Terminal context-compaction audit event. There are no update/delta variants.

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

use super::{AutoRetryStartEvent, Event, EventSink, Usage};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum RequestKind {
    AgentTurn,
    ContextCompaction,
}

/// Preserve legacy primary retry pairs; compaction retries emit only the
/// purpose-tagged auto_retry_start event.
pub fn retry_events_for_kind(
    provider: &str,
    model: &str,
    kind: RequestKind,
    attempt: u32,
    max_attempts: u32,
    delay_ms: u64,
    error: &str,
) -> Vec<Event> {
    match kind {
        RequestKind::AgentTurn => {
            super::retry_attempt_events(provider, model, attempt, max_attempts, delay_ms, error)
                .into_iter()
                .collect()
        }
        RequestKind::ContextCompaction => vec![Event::AutoRetryStart(AutoRetryStartEvent {
            attempt,
            max_attempts,
            delay_ms,
            error: error.to_string(),
            request_kind: Some(kind),
        })],
    }
}

#[allow(clippy::too_many_arguments)]
pub fn emit_retry_events_for_kind(
    sink: &mut dyn EventSink,
    provider: &str,
    model: &str,
    kind: RequestKind,
    attempt: u32,
    max_attempts: u32,
    delay_ms: u64,
    error: &str,
) {
    for event in retry_events_for_kind(
        provider,
        model,
        kind,
        attempt,
        max_attempts,
        delay_ms,
        error,
    ) {
        sink.emit(&event);
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub enum ContextCompactionReason {
    TokenThreshold,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub enum ContextCompactionStrategy {
    Summary,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub enum ContextCompactionStatus {
    Applied,
    Failed,
    Cancelled,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub enum ContextCompactionTokenBasis {
    Estimated,
}

/// One terminal record per actual compaction decision. `beforeTokens` and
/// `afterTokens` always use the same deterministic estimator; failed and
/// cancelled decisions leave `afterTokens == beforeTokens`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct ContextCompactionEvent {
    pub compaction_id: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub previous_compaction_id: Option<u64>,
    pub reason: ContextCompactionReason,
    pub strategy: ContextCompactionStrategy,
    pub status: ContextCompactionStatus,
    pub before_tokens: u64,
    pub after_tokens: u64,
    pub token_basis: ContextCompactionTokenBasis,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub observed_before_tokens: Option<u64>,
    pub compacted_through_turn: u32,
    pub kept_turns: u32,
    pub provider: String,
    pub model: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub summary: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub summary_usage: Option<Usage>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}
