//! Purpose-aware retry and backoff cancellation for context compaction.

mod agent_loop_support;

use std::collections::VecDeque;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use agent_loop_support::{assistant_text, base_config, large_tool_turn, valid_summary};
use velites::agent::{run, CompactionConfig, CompactionMode};
use velites::events::{
    AutoRetryStartEvent, ContextCompactionStatus, Event, Message, SharedMemorySink, StopReason,
};
use velites::provider::retry::RetryProvider;
use velites::provider::{CompletionRequest, Provider, ProviderError, RequestKind};

struct SequenceProvider {
    responses: Mutex<VecDeque<Result<Message, ProviderError>>>,
    kinds: Mutex<Vec<RequestKind>>,
}

impl SequenceProvider {
    fn new(responses: Vec<Result<Message, ProviderError>>) -> Self {
        Self {
            responses: Mutex::new(responses.into()),
            kinds: Mutex::new(Vec::new()),
        }
    }

    fn kinds(&self) -> Vec<RequestKind> {
        self.kinds.lock().unwrap().clone()
    }

    fn respond(&self, kind: RequestKind) -> Result<Message, ProviderError> {
        self.kinds.lock().unwrap().push(kind);
        self.responses
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or_else(|| Err(ProviderError::Fixture("script exhausted".into())))
    }
}

impl Provider for SequenceProvider {
    async fn complete(&self, _req: &CompletionRequest<'_>) -> Result<Message, ProviderError> {
        self.respond(RequestKind::AgentTurn)
    }

    async fn complete_with_kind(
        &self,
        _req: &CompletionRequest<'_>,
        kind: RequestKind,
    ) -> Result<Message, ProviderError> {
        self.respond(kind)
    }
}

fn retrying<P: Provider>(
    inner: P,
    max_retries: u32,
    base_delay: Duration,
    sink: SharedMemorySink,
    retry_started: Option<Arc<tokio::sync::Notify>>,
) -> RetryProvider<P> {
    RetryProvider::new(inner, max_retries, base_delay).with_on_attempt_failed(
        move |kind, attempt, max_attempts, delay, error| {
            velites::events::emit_retry_events_for_kind(
                &mut sink.clone(),
                "stub",
                "stub",
                kind,
                attempt,
                max_attempts,
                delay.as_millis() as u64,
                &error.to_string(),
            );
            if let Some(notify) = &retry_started {
                notify.notify_one();
            }
        },
    )
}

fn enabled() -> CompactionConfig {
    CompactionConfig {
        mode: CompactionMode::Summary,
        trigger_tokens: Some(1),
        keep_turns: 1,
        ..CompactionConfig::default()
    }
}

#[tokio::test]
async fn summary_transient_retry_emits_only_purpose_tagged_auto_retry_start() {
    let dir = tempfile::tempdir().unwrap();
    let mut config = base_config(dir.path().canonicalize().unwrap());
    config.compaction = enabled();
    let inner = SequenceProvider::new(vec![
        Ok(large_tool_turn(1)),
        Ok(large_tool_turn(2)),
        Err(ProviderError::Transient("summary boom".into())),
        Ok(valid_summary()),
        Ok(assistant_text("done", StopReason::Stop)),
    ]);
    let mut sink = SharedMemorySink::default();
    let provider = retrying(inner, 3, Duration::from_millis(1), sink.clone(), None);

    assert_eq!(run(config, &provider, &mut sink).await.unwrap(), 0);
    assert_eq!(
        provider.inner().kinds(),
        vec![
            RequestKind::AgentTurn,
            RequestKind::AgentTurn,
            RequestKind::ContextCompaction,
            RequestKind::ContextCompaction,
            RequestKind::AgentTurn,
        ]
    );
    let events = sink.events.lock().unwrap();
    let retries: Vec<&AutoRetryStartEvent> = events
        .iter()
        .filter_map(|event| match event {
            Event::AutoRetryStart(event) => Some(event),
            _ => None,
        })
        .collect();
    assert_eq!(retries.len(), 1);
    assert_eq!(
        retries[0].request_kind,
        Some(RequestKind::ContextCompaction)
    );
    assert!(events.iter().all(|event| {
        !matches!(event, Event::MessageEnd(payload) if payload.message.stop_reason == Some(StopReason::Error))
    }));
    assert!(events.iter().any(|event| {
        matches!(event, Event::ContextCompaction(payload) if payload.status == ContextCompactionStatus::Applied)
    }));
}

#[tokio::test]
async fn exhausted_summary_retries_continue_once_without_model_error_pollution() {
    let dir = tempfile::tempdir().unwrap();
    let mut config = base_config(dir.path().canonicalize().unwrap());
    config.compaction = enabled();
    let inner = SequenceProvider::new(vec![
        Ok(large_tool_turn(1)),
        Ok(large_tool_turn(2)),
        Err(ProviderError::Transient("summary boom".into())),
        Err(ProviderError::Transient("summary boom".into())),
        Ok(large_tool_turn(3)),
        Ok(assistant_text("done", StopReason::Stop)),
    ]);
    let mut sink = SharedMemorySink::default();
    let provider = retrying(inner, 1, Duration::from_millis(1), sink.clone(), None);

    assert_eq!(run(config, &provider, &mut sink).await.unwrap(), 0);
    assert_eq!(
        provider.inner().kinds().len(),
        6,
        "circuit prevents another summary"
    );
    let events = sink.events.lock().unwrap();
    assert_eq!(
        events
            .iter()
            .filter(|event| matches!(event, Event::AutoRetryStart(_)))
            .count(),
        1
    );
    assert!(events.iter().all(|event| {
        !matches!(event, Event::MessageEnd(payload) if payload.message.stop_reason == Some(StopReason::Error))
    }));
    assert!(events.iter().any(|event| {
        matches!(event, Event::ContextCompaction(payload) if payload.status == ContextCompactionStatus::Failed)
    }));
}

#[tokio::test]
async fn cancellation_interrupts_summary_backoff_without_another_attempt() {
    let dir = tempfile::tempdir().unwrap();
    let mut config = base_config(dir.path().canonicalize().unwrap());
    config.compaction = enabled();
    let cancel = config.cancel.clone();
    let inner = SequenceProvider::new(vec![
        Ok(large_tool_turn(1)),
        Ok(large_tool_turn(2)),
        Err(ProviderError::Transient("summary boom".into())),
        Ok(valid_summary()),
        Ok(assistant_text("unreachable", StopReason::Stop)),
    ]);
    let mut sink = SharedMemorySink::default();
    let retry_started = Arc::new(tokio::sync::Notify::new());
    let provider = Arc::new(retrying(
        inner,
        3,
        Duration::from_secs(60),
        sink.clone(),
        Some(Arc::clone(&retry_started)),
    ));
    let in_task = Arc::clone(&provider);
    let handle = tokio::spawn(async move {
        run(config, in_task.as_ref(), &mut sink)
            .await
            .map(|code| (code, sink))
    });

    retry_started.notified().await;
    cancel.cancel();
    let (code, sink) = tokio::time::timeout(Duration::from_secs(2), handle)
        .await
        .expect("cancellation must interrupt summary backoff")
        .unwrap()
        .unwrap();
    assert_eq!(code, 0);
    assert_eq!(provider.inner().kinds().len(), 3);
    let events = sink.events.lock().unwrap();
    assert!(events.iter().any(|event| {
        matches!(event, Event::ContextCompaction(payload) if payload.status == ContextCompactionStatus::Cancelled)
    }));
    assert!(events.iter().all(|event| {
        !matches!(event, Event::MessageEnd(payload) if payload.message.stop_reason == Some(StopReason::Error))
    }));
}
