//! Failure, budget, and cancellation semantics for context compaction.

mod agent_loop_support;

use std::collections::VecDeque;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use agent_loop_support::{
    assistant_text, base_config, large_tool_turn, session_messages, valid_summary,
    ScriptedProvider, VALID_SUMMARY,
};
use velites::agent::{run, CompactionConfig, CompactionFailurePolicy, CompactionMode};
use velites::budget::Budget;
use velites::events::{
    ContentBlock, ContextCompactionEvent, ContextCompactionStatus, EndReason, Event, MemorySink,
    Message, StopReason, Usage,
};
use velites::provider::{CompletionRequest, Provider, ProviderError, RequestKind};
use velites::session::SessionLog;

fn enabled(trigger_tokens: u64) -> CompactionConfig {
    CompactionConfig {
        mode: CompactionMode::Summary,
        trigger_tokens: Some(trigger_tokens),
        keep_turns: 1,
        ..CompactionConfig::default()
    }
}

fn compaction_events(sink: &MemorySink) -> Vec<&ContextCompactionEvent> {
    sink.events
        .iter()
        .filter_map(|event| match event {
            Event::ContextCompaction(event) => Some(event),
            _ => None,
        })
        .collect()
}

fn with_usage(mut message: Message) -> Message {
    message.usage = valid_summary().usage;
    message
}

fn invalid_summaries() -> Vec<(&'static str, Message)> {
    let mut length = valid_summary();
    length.stop_reason = Some(StopReason::Length);
    let mut tool_use = valid_summary();
    tool_use.stop_reason = Some(StopReason::ToolUse);
    tool_use.content.push(ContentBlock::ToolCall {
        id: "summary-tool".into(),
        name: "read".into(),
        arguments: serde_json::json!({"path": "secret.txt"}),
    });
    let mut error = valid_summary();
    error.stop_reason = Some(StopReason::Error);
    error.error_message = Some("summary failed".into());
    let mut image = valid_summary();
    image.content.push(ContentBlock::Image {
        media_type: "image/png".into(),
        byte_size: 1,
        sha256: "0".repeat(64),
        path: "summary.png".into(),
        bytes: None,
    });
    let mut multiple_text = valid_summary();
    multiple_text.content.push(ContentBlock::Text {
        text: "a second visible summary".into(),
    });
    vec![
        ("empty", with_usage(assistant_text("", StopReason::Stop))),
        ("length", length),
        ("toolUse", tool_use),
        ("error", error),
        (
            "missing sections",
            with_usage(assistant_text("## Decisions\n- only", StopReason::Stop)),
        ),
        ("image", image),
        ("multiple visible text blocks", multiple_text),
        (
            "not smaller",
            with_usage(assistant_text(
                &format!("{VALID_SUMMARY}\n{}", "extra context ".repeat(2_000)),
                StopReason::Stop,
            )),
        ),
    ]
}

#[tokio::test]
async fn invalid_summaries_continue_with_identical_history_and_open_circuit() {
    for (case, invalid) in invalid_summaries() {
        let dir = tempfile::tempdir().unwrap();
        let mut config = base_config(dir.path().canonicalize().unwrap());
        config.compaction = enabled(1);
        let first = large_tool_turn(1);
        let second = large_tool_turn(2);
        let expected_first = first.clone();
        let expected_second = second.clone();
        let provider = ScriptedProvider::new(vec![
            first,
            second,
            invalid,
            large_tool_turn(3),
            assistant_text("done", StopReason::Stop),
        ]);
        let mut sink = MemorySink::default();

        assert_eq!(
            run(config, &provider, &mut sink).await.unwrap(),
            0,
            "{case}"
        );

        let requests = provider.recorded();
        assert_eq!(requests.len(), 5, "{case}: one failed summary only");
        assert_eq!(requests[2].kind, RequestKind::ContextCompaction, "{case}");
        assert_eq!(requests[3].kind, RequestKind::AgentTurn, "{case}");
        assert_eq!(requests[4].kind, RequestKind::AgentTurn, "{case}");
        assert_eq!(requests[3].messages.len(), 5, "{case}: original history");
        assert_eq!(requests[3].messages[1], expected_first, "{case}");
        assert_eq!(requests[3].messages[3], expected_second, "{case}");
        assert_eq!(
            requests[4].messages.len(),
            7,
            "{case}: no retry after circuit opens"
        );

        let events = compaction_events(&sink);
        assert_eq!(events.len(), 1, "{case}");
        assert_eq!(events[0].status, ContextCompactionStatus::Failed, "{case}");
        assert_eq!(events[0].after_tokens, events[0].before_tokens, "{case}");
        assert_eq!(events[0].summary, None, "{case}");
        assert_eq!(events[0].summary_usage, valid_summary().usage, "{case}");
        assert!(events[0].error.is_some(), "{case}");
        assert_eq!(
            sink.events
                .iter()
                .filter(|event| matches!(event, Event::MessageEnd(_)))
                .count(),
            4,
            "{case}: summary failure must not emit a primary error message_end"
        );
    }
}

#[tokio::test]
async fn fail_policy_emits_terminal_error_pair_without_applying_summary() {
    let dir = tempfile::tempdir().unwrap();
    let mut config = base_config(dir.path().canonicalize().unwrap());
    config.compaction = enabled(1);
    config.compaction.failure_policy = CompactionFailurePolicy::Fail;
    config.session = Some(SessionLog::open(&dir.path().join("session")).unwrap());
    let provider = ScriptedProvider::new(vec![
        large_tool_turn(1),
        large_tool_turn(2),
        with_usage(assistant_text("not a structured summary", StopReason::Stop)),
    ]);
    let mut sink = MemorySink::default();

    assert_eq!(run(config, &provider, &mut sink).await.unwrap(), 0);
    let events = compaction_events(&sink);
    assert_eq!(events.len(), 1);
    assert_eq!(events[0].status, ContextCompactionStatus::Failed);
    assert_eq!(
        session_messages(dir.path()).len(),
        5,
        "no summary was appended"
    );

    let types: Vec<&str> = sink
        .events
        .iter()
        .rev()
        .take(3)
        .map(|event| match event {
            Event::ContextCompaction(_) => "context_compaction",
            Event::MessageEnd(_) => "message_end",
            Event::AgentEnd(_) => "agent_end",
            _ => "other",
        })
        .collect();
    assert_eq!(
        types,
        vec!["agent_end", "message_end", "context_compaction"]
    );
    let terminal = sink
        .events
        .iter()
        .rev()
        .find_map(|event| match event {
            Event::MessageEnd(event) => Some(&event.message),
            _ => None,
        })
        .unwrap();
    assert_eq!(terminal.stop_reason, Some(StopReason::Error));
    assert_eq!(terminal.usage, Some(Usage::default()));
    assert!(terminal
        .error_message
        .as_deref()
        .unwrap_or_default()
        .contains("context compaction failed"));
    match sink.events.last().unwrap() {
        Event::AgentEnd(event) => {
            assert!(event
                .error
                .as_deref()
                .unwrap_or_default()
                .contains("context compaction failed"));
            assert_eq!(event.reason, None);
        }
        other => panic!("expected agent_end, got {other:?}"),
    }
}

#[tokio::test]
async fn summary_usage_counts_toward_budget_without_consuming_turn_index() {
    let dir = tempfile::tempdir().unwrap();
    let mut config = base_config(dir.path().canonicalize().unwrap());
    config.budget = Budget::new(None, Some(60), Duration::from_secs(3600));
    config.session = Some(SessionLog::open(&dir.path().join("session")).unwrap());
    config.compaction = enabled(1);
    let mut second = large_tool_turn(2);
    second.usage = Some(Usage {
        input: 10,
        output: 0,
        cache_read: 0,
    });
    let provider = ScriptedProvider::new(vec![
        large_tool_turn(1),
        second,
        valid_summary(),
        assistant_text("wrap up", StopReason::Stop),
    ]);
    let mut sink = MemorySink::default();

    assert_eq!(run(config, &provider, &mut sink).await.unwrap(), 0);
    assert_eq!(
        sink.events
            .iter()
            .filter(|event| matches!(event, Event::TurnStart(_)))
            .count(),
        3,
        "two primary turns plus exactly one wrap-up"
    );
    match sink.events.last().unwrap() {
        Event::AgentEnd(event) => assert_eq!(event.reason, Some(EndReason::BudgetExceeded)),
        other => panic!("expected agent_end, got {other:?}"),
    }
    let requests = provider.recorded();
    assert_eq!(requests.len(), 4);
    assert_eq!(requests[3].messages.len(), 5);
    assert!(matches!(
        &requests[3].messages.last().unwrap().content[0],
        ContentBlock::Text { text } if text.contains("FINAL turn") && text.contains("--max-tokens")
    ));
    assert_eq!(
        session_messages(dir.path())
            .iter()
            .filter(|message| matches!(&message.content[0], ContentBlock::Text { text } if text.contains("FINAL turn")))
            .count(),
        1
    );
}

#[tokio::test]
async fn exhausted_deadline_gets_wrap_up_before_any_summary_call() {
    let dir = tempfile::tempdir().unwrap();
    let mut config = base_config(dir.path().canonicalize().unwrap());
    config.budget = Budget::new(None, None, Duration::ZERO);
    config.compaction = enabled(1);
    let provider = ScriptedProvider::new(vec![assistant_text("wrap up", StopReason::Stop)]);
    let mut sink = MemorySink::default();

    assert_eq!(run(config, &provider, &mut sink).await.unwrap(), 0);
    assert_eq!(provider.recorded().len(), 1);
    assert!(provider
        .recorded()
        .iter()
        .all(|request| request.kind == RequestKind::AgentTurn));
    assert!(compaction_events(&sink).is_empty());
    match sink.events.last().unwrap() {
        Event::AgentEnd(event) => assert_eq!(event.reason, Some(EndReason::BudgetExceeded)),
        other => panic!("expected agent_end, got {other:?}"),
    }
}

struct BlockingSummaryProvider {
    primary: Mutex<VecDeque<Message>>,
    summary_calls: AtomicUsize,
    started: tokio::sync::Notify,
}

impl BlockingSummaryProvider {
    fn new(primary: Vec<Message>) -> Self {
        Self {
            primary: Mutex::new(primary.into()),
            summary_calls: AtomicUsize::new(0),
            started: tokio::sync::Notify::new(),
        }
    }
}

impl Provider for BlockingSummaryProvider {
    async fn complete(&self, _req: &CompletionRequest<'_>) -> Result<Message, ProviderError> {
        self.primary
            .lock()
            .unwrap()
            .pop_front()
            .ok_or_else(|| ProviderError::Fixture("unexpected extra primary call".into()))
    }

    async fn complete_with_kind(
        &self,
        _req: &CompletionRequest<'_>,
        kind: RequestKind,
    ) -> Result<Message, ProviderError> {
        assert_eq!(kind, RequestKind::ContextCompaction);
        self.summary_calls.fetch_add(1, Ordering::SeqCst);
        self.started.notify_one();
        std::future::pending::<Result<Message, ProviderError>>().await
    }
}

#[tokio::test]
async fn cancellation_interrupts_summary_http_without_applying_or_validating_outputs() {
    let dir = tempfile::tempdir().unwrap();
    let mut config = base_config(dir.path().canonicalize().unwrap());
    config.compaction = enabled(1);
    config.require_output = vec!["missing.txt".into()];
    config.session = Some(SessionLog::open(&dir.path().join("session")).unwrap());
    let cancel = config.cancel.clone();
    let provider = Arc::new(BlockingSummaryProvider::new(vec![
        large_tool_turn(1),
        large_tool_turn(2),
    ]));
    let in_task = Arc::clone(&provider);
    let mut sink = MemorySink::default();
    let handle = tokio::spawn(async move {
        let result = run(config, in_task.as_ref(), &mut sink).await;
        (result, sink)
    });

    provider.started.notified().await;
    cancel.cancel();
    let (result, sink) = tokio::time::timeout(Duration::from_secs(2), handle)
        .await
        .expect("cancellation must interrupt the HTTP future")
        .unwrap();
    assert_eq!(result.unwrap(), 0);
    assert_eq!(provider.summary_calls.load(Ordering::SeqCst), 1);

    let events = compaction_events(&sink);
    assert_eq!(events.len(), 1);
    assert_eq!(events[0].status, ContextCompactionStatus::Cancelled);
    assert_eq!(events[0].after_tokens, events[0].before_tokens);
    assert_eq!(events[0].summary_usage, None);
    assert_eq!(events[0].error, None);
    assert!(sink
        .events
        .iter()
        .all(|event| !matches!(event, Event::OutputsValidation(_))));
    match sink.events.last().unwrap() {
        Event::AgentEnd(event) => assert_eq!(event.reason, Some(EndReason::Cancelled)),
        other => panic!("expected agent_end, got {other:?}"),
    }
    assert_eq!(session_messages(dir.path()).len(), 5);
    assert_eq!(
        sink.events
            .iter()
            .filter(|event| matches!(event, Event::MessageEnd(_)))
            .count(),
        2,
        "cancelled summary has no assistant message_end"
    );
}
