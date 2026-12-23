//! Opt-in, whole-turn context compaction. Planning and validation never mutate
//! the model history; a successful session append is the last fallible step
//! before one synchronous candidate/state replacement.

use crate::events::{
    ContentBlock, ContextCompactionEvent, ContextCompactionReason, ContextCompactionStatus,
    ContextCompactionStrategy, ContextCompactionTokenBasis, EndReason, Event, EventSink, Message,
    MessageEndEvent, Role, StopReason, Usage,
};
use crate::provider::{model_error_message, CompletionRequest, Provider, RequestKind};

use super::AgentConfig;

const SUMMARY_PROMPT: &str = "You are performing context compaction v1 for an agent run. Summarize the supplied earlier conversation for continuation of the same task. Preserve concrete decisions, active constraints, relevant paths, unfinished work, and tool evidence; do not preserve hidden thinking verbatim. Do not copy secrets, credentials, tokens, or secret_ref values. Return exactly these five Markdown sections in this order, with non-empty content and no preamble or additional level-two headings:\n## Decisions\n## Constraints\n## Paths\n## Open Tasks\n## Tool Evidence";
const REQUIRED_HEADINGS: [&str; 5] = [
    "## Decisions",
    "## Constraints",
    "## Paths",
    "## Open Tasks",
    "## Tool Evidence",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CompactionMode {
    Off,
    Summary,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CompactionFailurePolicy {
    Continue,
    Fail,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CompactionConfig {
    pub mode: CompactionMode,
    pub trigger_tokens: Option<u64>,
    pub keep_turns: u32,
    pub failure_policy: CompactionFailurePolicy,
}

impl Default for CompactionConfig {
    fn default() -> Self {
        Self {
            mode: CompactionMode::Off,
            trigger_tokens: None,
            keep_turns: 3,
            failure_policy: CompactionFailurePolicy::Continue,
        }
    }
}

#[derive(Default)]
pub(super) struct CompactionState {
    generation: u64,
    previous_compaction_id: Option<u64>,
    covered_through_turn: u32,
    previous_summary: Option<String>,
    last_primary_usage: Option<Usage>,
    circuit_open: bool,
}

impl CompactionState {
    pub(super) fn observe_primary(&mut self, usage: Option<&Usage>) {
        self.last_primary_usage = usage.cloned();
    }
}

#[derive(Default)]
pub(super) struct CompactionAccounting {
    pub total_tokens: u64,
    pub final_error: Option<String>,
    pub end_reason: Option<EndReason>,
}

pub(super) enum CompactionStep {
    Proceed,
    Continue,
    End,
}

struct CompactionPlan {
    id: u64,
    previous_id: Option<u64>,
    fold_start: usize,
    fold_end: usize,
    compacted_through_turn: u32,
    kept_turns: u32,
    before_tokens: u64,
    observed_before_tokens: Option<u64>,
}

impl CompactionPlan {
    fn event(
        &self,
        config: &AgentConfig,
        status: ContextCompactionStatus,
        after_tokens: u64,
        summary: Option<String>,
        summary_usage: Option<Usage>,
        error: Option<String>,
    ) -> Event {
        Event::ContextCompaction(ContextCompactionEvent {
            compaction_id: self.id,
            previous_compaction_id: self.previous_id,
            reason: ContextCompactionReason::TokenThreshold,
            strategy: ContextCompactionStrategy::Summary,
            status,
            before_tokens: self.before_tokens,
            after_tokens,
            token_basis: ContextCompactionTokenBasis::Estimated,
            observed_before_tokens: self.observed_before_tokens,
            compacted_through_turn: self.compacted_through_turn,
            kept_turns: self.kept_turns,
            provider: config.provider_name.clone(),
            model: config.model.clone(),
            summary,
            summary_usage,
            error,
        })
    }
}

pub(super) async fn maybe_compact<P: Provider>(
    config: &mut AgentConfig,
    state: &mut CompactionState,
    provider: &P,
    messages: &mut Vec<Message>,
    turn_index: u32,
    accounting: &mut CompactionAccounting,
    sink: &mut dyn EventSink,
) -> anyhow::Result<CompactionStep> {
    let Some(plan) = plan(config, state, messages, turn_index) else {
        return Ok(CompactionStep::Proceed);
    };
    let summary_system = format!("{}\n\n{SUMMARY_PROMPT}", config.system_prompt);
    let mut summary_messages = vec![messages[0].clone()];
    if let Some(previous) = &state.previous_summary {
        summary_messages.push(Message::user(previous.clone()));
    }
    summary_messages.extend_from_slice(&messages[plan.fold_start..plan.fold_end]);
    let response = {
        let summary_tools: Vec<_> = config.tools.iter().map(|kind| kind.spec()).collect();
        let request = CompletionRequest {
            model: &config.model,
            system: &summary_system,
            messages: &summary_messages,
            tools: &summary_tools,
            thinking: config.thinking.as_deref(),
        };
        tokio::select! {
        response = provider.complete_with_kind(&request, RequestKind::ContextCompaction) => response,
        _ = config.cancel.wait() => {
            state.generation = plan.id;
            sink.emit(&plan.event(
                config,
                ContextCompactionStatus::Cancelled,
                plan.before_tokens,
                None,
                None,
                None,
            ));
            accounting.end_reason = Some(EndReason::Cancelled);
            return Ok(CompactionStep::End);
        }
        }
    };

    let summary_usage = response
        .as_ref()
        .ok()
        .and_then(|message| message.usage.clone());
    if let Some(usage) = &summary_usage {
        accounting.total_tokens = accounting
            .total_tokens
            .saturating_add(usage.input)
            .saturating_add(usage.output)
            .saturating_add(usage.cache_read);
    }
    let summary = match response {
        Err(error) => {
            return Ok(fail(
                config,
                state,
                &plan,
                sink,
                error.to_string(),
                summary_usage,
                &mut accounting.final_error,
            ));
        }
        Ok(message) => match validate_summary(&message) {
            Ok(summary) => summary,
            Err(error) => {
                return Ok(fail(
                    config,
                    state,
                    &plan,
                    sink,
                    error,
                    summary_usage,
                    &mut accounting.final_error,
                ));
            }
        },
    };
    let (candidate, after_tokens) = match candidate(&plan, state, messages, &summary) {
        Ok(candidate) => candidate,
        Err(error) => {
            return Ok(fail(
                config,
                state,
                &plan,
                sink,
                error,
                summary_usage,
                &mut accounting.final_error,
            ));
        }
    };
    if let Err(error) = apply_candidate(state, &plan, messages, candidate, &summary, |message| {
        super::append_session(&mut config.session, message)
    }) {
        let error = format!("failed to append context compaction summary to session: {error}");
        state.generation = plan.id;
        state.circuit_open = true;
        sink.emit(&plan.event(
            config,
            ContextCompactionStatus::Failed,
            plan.before_tokens,
            None,
            summary_usage,
            Some(error.clone()),
        ));
        return Err(anyhow::anyhow!(error));
    }
    sink.emit(&plan.event(
        config,
        ContextCompactionStatus::Applied,
        after_tokens,
        Some(summary),
        summary_usage,
        None,
    ));
    Ok(CompactionStep::Continue)
}

fn plan(
    config: &AgentConfig,
    state: &CompactionState,
    messages: &[Message],
    turn_index: u32,
) -> Option<CompactionPlan> {
    if config.compaction.mode != CompactionMode::Summary || state.circuit_open {
        return None;
    }
    let trigger = config.compaction.trigger_tokens?;
    let keep_turns = config.compaction.keep_turns as usize;
    if keep_turns == 0 || messages.is_empty() || validate_tool_pairs(messages).is_err() {
        return None;
    }
    let prefix = 1 + usize::from(state.previous_summary.is_some());
    if messages.len() <= prefix
        || state
            .previous_summary
            .as_ref()
            .is_some_and(|summary| messages.get(1) != Some(&Message::user(summary.clone())))
    {
        return None;
    }
    let assistants: Vec<usize> = messages[prefix..]
        .iter()
        .enumerate()
        .filter_map(|(index, message)| (message.role == Role::Assistant).then_some(index + prefix))
        .collect();
    if assistants.len() <= keep_turns {
        return None;
    }
    let fold_end = assistants[assistants.len() - keep_turns];
    let fold_start = prefix;
    let before_tokens = estimate_messages(messages);
    let observed_before_tokens = state
        .last_primary_usage
        .as_ref()
        .map(|usage| usage.input.saturating_add(usage.cache_read));
    if before_tokens.max(observed_before_tokens.unwrap_or(0)) < trigger {
        return None;
    }
    let folded_turns = u32::try_from(assistants.len() - keep_turns).unwrap_or(u32::MAX);
    Some(CompactionPlan {
        id: state.generation.saturating_add(1),
        previous_id: state.previous_compaction_id,
        fold_start,
        fold_end,
        compacted_through_turn: state
            .covered_through_turn
            .saturating_add(folded_turns)
            .min(turn_index),
        kept_turns: config.compaction.keep_turns,
        before_tokens,
        observed_before_tokens,
    })
}

fn candidate(
    plan: &CompactionPlan,
    state: &CompactionState,
    messages: &[Message],
    summary: &str,
) -> Result<(Vec<Message>, u64), String> {
    let mut candidate = Vec::with_capacity(messages.len() - (plan.fold_end - plan.fold_start) + 1);
    candidate.push(messages[0].clone());
    candidate.push(Message::user(summary.to_string()));
    candidate.extend_from_slice(&messages[plan.fold_end..]);
    if candidate[0] != messages[0] || candidate[2..] != messages[plan.fold_end..] {
        return Err("context compaction changed the protected history suffix".into());
    }
    if state.previous_summary.is_some() && candidate.len() >= messages.len() {
        return Err("context compaction did not replace the previous summary".into());
    }
    validate_tool_pairs(&candidate)?;
    let after_tokens = estimate_messages(&candidate);
    if after_tokens >= plan.before_tokens {
        return Err("context compaction summary does not reduce estimated tokens".into());
    }
    Ok((candidate, after_tokens))
}

fn apply_candidate(
    state: &mut CompactionState,
    plan: &CompactionPlan,
    messages: &mut Vec<Message>,
    candidate: Vec<Message>,
    summary: &str,
    append: impl FnOnce(&Message) -> anyhow::Result<()>,
) -> anyhow::Result<()> {
    append(&Message::user(summary.to_string()))?;
    *messages = candidate;
    state.generation = plan.id;
    state.previous_compaction_id = Some(plan.id);
    state.covered_through_turn = plan.compacted_through_turn;
    state.previous_summary = Some(summary.to_string());
    Ok(())
}

fn fail(
    config: &AgentConfig,
    state: &mut CompactionState,
    plan: &CompactionPlan,
    sink: &mut dyn EventSink,
    error: String,
    summary_usage: Option<Usage>,
    final_error: &mut Option<String>,
) -> CompactionStep {
    let error = format!("context compaction failed: {error}");
    state.generation = plan.id;
    state.circuit_open = true;
    sink.emit(&plan.event(
        config,
        ContextCompactionStatus::Failed,
        plan.before_tokens,
        None,
        summary_usage,
        Some(error.clone()),
    ));
    match config.compaction.failure_policy {
        CompactionFailurePolicy::Continue => CompactionStep::Continue,
        CompactionFailurePolicy::Fail => {
            let message = model_error_message(&config.provider_name, &config.model, error.clone());
            sink.emit(&Event::MessageEnd(MessageEndEvent { message }));
            *final_error = Some(error);
            CompactionStep::End
        }
    }
}

fn validate_summary(message: &Message) -> Result<String, String> {
    if message.stop_reason != Some(StopReason::Stop) || message.error_message.is_some() {
        return Err("summary response did not finish with stopReason=stop".into());
    }
    // Reasoning and provider_data stay private; only visible text may cross
    // into the candidate summary and context_compaction event.
    let mut visible = None;
    for block in &message.content {
        match block {
            ContentBlock::Text { text } if visible.is_none() => visible = Some(text),
            ContentBlock::Text { .. } => {
                return Err("summary response contains multiple visible text blocks".into());
            }
            ContentBlock::Thinking { .. } => {}
            _ => return Err("summary response contains toolCall/image content".into()),
        }
    }
    let text = visible
        .ok_or_else(|| "summary response has no visible text block".to_string())?
        .trim();
    if text.is_empty() {
        return Err("summary response is empty".into());
    }
    let mut rest = text;
    for (index, heading) in REQUIRED_HEADINGS.iter().enumerate() {
        let after_heading = rest
            .strip_prefix(heading)
            .ok_or_else(|| "summary response is missing the fixed structure".to_string())?;
        if !after_heading.starts_with('\n') {
            return Err("summary response has a malformed fixed heading".into());
        }
        if index + 1 == REQUIRED_HEADINGS.len() {
            if after_heading.trim().is_empty() || after_heading.contains("\n## ") {
                return Err("summary response has an empty or extra final section".into());
            }
        } else {
            let boundary = after_heading
                .find("\n## ")
                .ok_or_else(|| "summary response is missing a fixed section".to_string())?;
            if after_heading[..boundary].trim().is_empty() {
                return Err("summary response contains an empty fixed section".into());
            }
            rest = &after_heading[boundary + 1..];
        }
    }
    Ok(text.to_string())
}

fn validate_tool_pairs(messages: &[Message]) -> Result<(), String> {
    let mut pending = std::collections::HashSet::new();
    for message in messages {
        match message.role {
            Role::Assistant => {
                if !pending.is_empty() {
                    return Err("assistant history contains unanswered tool calls".into());
                }
                for block in &message.content {
                    if let crate::events::ContentBlock::ToolCall { id, .. } = block {
                        if !pending.insert(id.clone()) {
                            return Err(format!("duplicate tool call id {id}"));
                        }
                    }
                }
            }
            Role::ToolResult => {
                let id = message
                    .tool_call_id
                    .as_ref()
                    .ok_or_else(|| "tool result has no toolCallId".to_string())?;
                if !pending.remove(id) {
                    return Err(format!("orphan tool result {id}"));
                }
            }
            Role::User if !pending.is_empty() => {
                return Err("user notice interrupts an incomplete tool group".into());
            }
            Role::User => {}
        }
    }
    if pending.is_empty() {
        Ok(())
    } else {
        Err("history ends with unanswered tool calls".into())
    }
}

fn add_estimated_tokens(total: u64, encoded_bytes: u64) -> u64 {
    total.saturating_add(encoded_bytes.saturating_add(3) / 4)
}

fn estimate_messages(messages: &[Message]) -> u64 {
    messages.iter().fold(0_u64, |total, message| {
        let bytes = serde_json::to_vec(message)
            .map(|encoded| encoded.len() as u64)
            .unwrap_or(u64::MAX);
        add_estimated_tokens(total, bytes)
    })
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::*;
    use crate::budget::Budget;
    use crate::cancel::CancelToken;
    use crate::events::ContentBlock;

    fn tool_turn(id: &str, size: usize) -> Message {
        let mut message = Message::bare(
            Role::Assistant,
            vec![
                ContentBlock::Text {
                    text: "x".repeat(size),
                },
                ContentBlock::ToolCall {
                    id: id.into(),
                    name: "read".into(),
                    arguments: serde_json::json!({"path": "missing.txt"}),
                },
            ],
        );
        message.stop_reason = Some(StopReason::ToolUse);
        message
    }

    fn config() -> AgentConfig {
        AgentConfig {
            name: None,
            provider_name: "stub".into(),
            model: "stub".into(),
            thinking: None,
            system_prompt: "system".into(),
            instruction: "instruction".into(),
            tools: vec![],
            budget: Budget::new(None, None, Duration::from_secs(60)),
            require_output: vec![],
            session: None,
            cwd: std::env::current_dir().unwrap(),
            read_roots: vec![],
            skill_dirs: vec![],
            sandbox: None,
            cancel: CancelToken::new(),
            compaction: CompactionConfig {
                mode: CompactionMode::Summary,
                trigger_tokens: Some(u64::MAX),
                keep_turns: 1,
                failure_policy: CompactionFailurePolicy::Continue,
            },
        }
    }

    fn plan_for(messages: &[Message]) -> CompactionPlan {
        CompactionPlan {
            id: 1,
            previous_id: None,
            fold_start: 1,
            fold_end: 3,
            compacted_through_turn: 1,
            kept_turns: 1,
            before_tokens: estimate_messages(messages),
            observed_before_tokens: None,
        }
    }

    #[test]
    fn candidate_preserves_private_provider_data_and_image_bytes() {
        let old = tool_turn("old", 2_000);
        let old_result = Message::tool_result(
            "old".into(),
            "read".into(),
            vec![ContentBlock::Text { text: "old".into() }],
            false,
        );
        let mut recent = tool_turn("recent", 100);
        recent.provider_data = Some(serde_json::json!({
            "anthropicThinkingBlocks": [
                {"type": "thinking", "thinking": "signed", "signature": "sig"}
            ]
        }));
        let recent_result = Message::tool_result(
            "recent".into(),
            "read_media".into(),
            vec![ContentBlock::image(
                "image/png".into(),
                "contact.png".into(),
                vec![1, 2, 3, 4],
            )],
            false,
        );
        let messages = vec![
            Message::user("initial".into()),
            old,
            old_result,
            recent,
            recent_result,
        ];
        let plan = plan_for(&messages);
        let (candidate, after) = candidate(&plan, &CompactionState::default(), &messages, "small")
            .expect("candidate should shrink");

        assert!(after < plan.before_tokens);
        assert_eq!(candidate[0], messages[0]);
        assert_eq!(candidate[2..], messages[3..]);
        let (
            ContentBlock::Image {
                bytes: Some(actual),
                ..
            },
            ContentBlock::Image {
                bytes: Some(expected),
                ..
            },
        ) = (&candidate[3].content[0], &messages[4].content[0])
        else {
            panic!("private image bytes must survive candidate construction")
        };
        assert!(std::sync::Arc::ptr_eq(&actual.0, &expected.0));
    }

    #[test]
    fn session_append_failure_does_not_half_apply() {
        let mut messages = vec![Message::user("original".into())];
        let original = messages.clone();
        let mut state = CompactionState::default();
        let plan = CompactionPlan {
            id: 7,
            compacted_through_turn: 6,
            ..plan_for(&messages)
        };
        let candidate = vec![
            Message::user("initial".into()),
            Message::user("summary".into()),
        ];

        let error = apply_candidate(
            &mut state,
            &plan,
            &mut messages,
            candidate,
            "summary",
            |_| Err(anyhow::anyhow!("injected session failure")),
        )
        .unwrap_err();

        assert!(error.to_string().contains("injected session failure"));
        assert_eq!(messages, original);
        assert_eq!(state.generation, 0);
        assert_eq!(state.previous_compaction_id, None);
        assert_eq!(state.covered_through_turn, 0);
        assert_eq!(state.previous_summary, None);
    }

    #[test]
    fn pressure_and_estimation_use_saturating_arithmetic() {
        assert_eq!(add_estimated_tokens(u64::MAX - 1, 8), u64::MAX);
        assert_eq!(add_estimated_tokens(0, u64::MAX), u64::MAX / 4);
        let messages = vec![
            Message::user("initial".into()),
            tool_turn("old", 100),
            Message::tool_result("old".into(), "read".into(), vec![], false),
            tool_turn("recent", 100),
            Message::tool_result("recent".into(), "read".into(), vec![], false),
        ];
        let state = CompactionState {
            last_primary_usage: Some(Usage {
                input: u64::MAX,
                output: 0,
                cache_read: 1,
            }),
            ..CompactionState::default()
        };
        let plan = plan(&config(), &state, &messages, 2).expect("saturated pressure triggers");
        assert_eq!(plan.observed_before_tokens, Some(u64::MAX));
    }

    #[test]
    fn orphan_tool_messages_are_rejected() {
        let orphan = Message::tool_result("orphan".into(), "read".into(), vec![], false);
        assert!(validate_tool_pairs(&[orphan]).is_err());
        assert!(validate_tool_pairs(&[
            Message::user("initial".into()),
            tool_turn("unanswered", 10),
        ])
        .is_err());
    }

    #[test]
    fn fixed_structure_rejects_empty_and_extra_sections() {
        let valid = "## Decisions\n- d\n\n## Constraints\n- c\n\n## Paths\n- p\n\n## Open Tasks\n- o\n\n## Tool Evidence\n- t";
        let mut message = Message::bare(
            Role::Assistant,
            vec![ContentBlock::Text { text: valid.into() }],
        );
        message.stop_reason = Some(StopReason::Stop);
        assert_eq!(validate_summary(&message).unwrap(), valid);

        message.content[0] = ContentBlock::Text {
            text: valid.replace("## Paths\n- p", "## Paths\n\n## Open Tasks\n- o"),
        };
        assert!(validate_summary(&message).is_err());
        message.content[0] = ContentBlock::Text {
            text: format!("{valid}\n\n## Extra\n- no"),
        };
        assert!(validate_summary(&message).is_err());
        message.content[0] = ContentBlock::Text {
            text: valid.replacen("## Decisions", "## Decisions-extra", 1),
        };
        assert!(validate_summary(&message).is_err());
    }
}
