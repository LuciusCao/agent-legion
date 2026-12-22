#![allow(dead_code)]
//! Shared offline driver for the agent-loop integration test topics.

use std::collections::VecDeque;
use std::path::PathBuf;
use std::sync::Mutex;
use std::time::Duration;

use velites::agent::AgentConfig;
use velites::budget::Budget;
use velites::cancel::CancelToken;
use velites::events::{
    ContentBlock, Event, MemorySink, Message, Role, StopReason, ToolExecutionEndEvent,
};
use velites::provider::{CompletionRequest, Provider, ProviderError, RequestKind};

/// Minimal offline agent-loop config: canonical cwd (the sandbox root),
/// no OS sandbox, no session mirror, generous budgets, a never-cancelled
/// token. Individual tests override the fields they exercise.
pub(crate) fn base_config(cwd: PathBuf) -> AgentConfig {
    AgentConfig {
        name: Some("inline-test".into()),
        provider_name: "stub".into(),
        model: "stub".into(),
        thinking: None,
        system_prompt: "test system prompt".into(),
        instruction: "test instruction".into(),
        tools: Vec::new(),
        budget: Budget::new(None, None, Duration::from_secs(3600)),
        require_output: Vec::new(),
        session: None,
        cwd,
        read_roots: Vec::new(),
        skill_dirs: Vec::new(),
        sandbox: None,
        cancel: CancelToken::new(),
        compaction: Default::default(),
    }
}

pub(crate) fn assistant_text(text: &str, stop_reason: StopReason) -> Message {
    let mut message = Message::bare(
        Role::Assistant,
        vec![ContentBlock::Text { text: text.into() }],
    );
    message.stop_reason = Some(stop_reason);
    message
}

pub(crate) fn assistant_tool_call(id: &str, name: &str, arguments: serde_json::Value) -> Message {
    let mut message = Message::bare(
        Role::Assistant,
        vec![ContentBlock::ToolCall {
            id: id.into(),
            name: name.into(),
            arguments,
        }],
    );
    message.stop_reason = Some(StopReason::ToolUse);
    message
}

pub(crate) const VALID_SUMMARY: &str = "## Decisions\n- Keep the current approach.\n\n## Constraints\n- Preserve every active constraint.\n\n## Paths\n- out/result.json\n\n## Open Tasks\n- Finish the response.\n\n## Tool Evidence\n- Earlier tool evidence is summarized.";

pub(crate) fn valid_summary() -> Message {
    let mut message = assistant_text(VALID_SUMMARY, StopReason::Stop);
    message.usage = Some(velites::events::Usage {
        input: 30,
        output: 20,
        cache_read: 5,
    });
    message
}

pub(crate) fn large_tool_turn(turn: u32) -> Message {
    let mut message = Message::bare(
        Role::Assistant,
        vec![
            ContentBlock::Text {
                text: format!(
                    "turn {turn}: {} {}",
                    "ascii context ".repeat(12),
                    "数学上下文".repeat(12)
                ),
            },
            ContentBlock::ToolCall {
                id: format!("call-{turn}"),
                name: "read".into(),
                arguments: serde_json::json!({"path": format!("missing-{turn}.txt")}),
            },
        ],
    );
    message.stop_reason = Some(StopReason::ToolUse);
    message.usage = Some(Default::default());
    message
}

#[derive(Debug, Clone)]
pub(crate) struct RecordedRequest {
    pub(crate) kind: RequestKind,
    pub(crate) model: String,
    pub(crate) system: String,
    pub(crate) thinking: Option<String>,
    pub(crate) tool_names: Vec<String>,
    pub(crate) messages: Vec<Message>,
}

/// Deterministic provider: replays scripted responses and records every request.
pub(crate) struct ScriptedProvider {
    responses: Mutex<VecDeque<Message>>,
    requests: Mutex<Vec<RecordedRequest>>,
}

impl ScriptedProvider {
    pub(crate) fn new(responses: Vec<Message>) -> Self {
        Self {
            responses: Mutex::new(responses.into()),
            requests: Mutex::new(Vec::new()),
        }
    }

    pub(crate) fn requests(&self) -> Vec<Vec<Message>> {
        self.recorded()
            .into_iter()
            .map(|request| request.messages)
            .collect()
    }

    pub(crate) fn recorded(&self) -> Vec<RecordedRequest> {
        self.requests.lock().expect("requests poisoned").clone()
    }

    fn respond(
        &self,
        req: &CompletionRequest<'_>,
        kind: RequestKind,
    ) -> Result<Message, ProviderError> {
        self.requests
            .lock()
            .expect("requests poisoned")
            .push(RecordedRequest {
                kind,
                model: req.model.to_string(),
                system: req.system.to_string(),
                thinking: req.thinking.map(str::to_string),
                tool_names: req.tools.iter().map(|tool| tool.name.clone()).collect(),
                messages: req.messages.to_vec(),
            });
        self.responses
            .lock()
            .expect("responses poisoned")
            .pop_front()
            .ok_or_else(|| ProviderError::Fixture("script exhausted".into()))
    }
}

impl Provider for ScriptedProvider {
    async fn complete(&self, req: &CompletionRequest<'_>) -> Result<Message, ProviderError> {
        self.respond(req, RequestKind::AgentTurn)
    }

    async fn complete_with_kind(
        &self,
        req: &CompletionRequest<'_>,
        kind: RequestKind,
    ) -> Result<Message, ProviderError> {
        self.respond(req, kind)
    }
}

pub(crate) fn event_type(event: &Event) -> &'static str {
    match event {
        Event::Session(_) => "session",
        Event::AgentStart(_) => "agent_start",
        Event::AgentEnd(_) => "agent_end",
        Event::TurnStart(_) => "turn_start",
        Event::TurnEnd(_) => "turn_end",
        Event::MessageStart(_) => "message_start",
        Event::MessageEnd(_) => "message_end",
        Event::AutoRetryStart(_) => "auto_retry_start",
        Event::ToolExecutionStart(_) => "tool_execution_start",
        Event::ToolExecutionEnd(_) => "tool_execution_end",
        Event::OutputsValidation(_) => "outputs_validation",
        Event::ContextCompaction(_) => "context_compaction",
    }
}

pub(crate) fn event_types(sink: &MemorySink) -> Vec<&'static str> {
    sink.events.iter().map(event_type).collect()
}

pub(crate) fn turn_starts(sink: &MemorySink) -> usize {
    event_types(sink)
        .into_iter()
        .filter(|kind| *kind == "turn_start")
        .count()
}

pub(crate) fn tool_execution_ends(sink: &MemorySink) -> Vec<&ToolExecutionEndEvent> {
    sink.events
        .iter()
        .filter_map(|event| match event {
            Event::ToolExecutionEnd(event) => Some(event),
            _ => None,
        })
        .collect()
}

/// Session mirror messages (`agent_end` carries no history since schema
/// v2, so injected user notices are verified via the session log).
pub(crate) fn session_messages(dir: &std::path::Path) -> Vec<Message> {
    std::fs::read_to_string(dir.join("session/session.jsonl"))
        .expect("session log missing")
        .lines()
        .map(|line| serde_json::from_str(line).expect("session lines are NDJSON Messages"))
        .collect()
}
