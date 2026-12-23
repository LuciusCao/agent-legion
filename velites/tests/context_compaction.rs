//! Offline context-compaction happy paths, retention boundaries, and long history.

mod agent_loop_support;
#[allow(dead_code)]
mod common;

use std::collections::{BTreeMap, HashSet};

use agent_loop_support::{
    assistant_text, base_config, event_types, large_tool_turn, session_messages, valid_summary,
    ScriptedProvider, VALID_SUMMARY,
};
use common::{MockResponse, MockServer, RecordedRequest};
use serde_json::{json, Value};
use velites::agent::{run, CompactionConfig, CompactionMode};
use velites::events::{
    ContentBlock, ContextCompactionEvent, ContextCompactionStatus, ContextCompactionStrategy,
    ContextCompactionTokenBasis, Event, MemorySink, Message, Role, StopReason, Usage,
};
use velites::provider::anthropic::AnthropicProvider;
use velites::provider::openai_compat::OpenAiCompatProvider;
use velites::provider::RequestKind;
use velites::session::SessionLog;
use velites::tools::ToolKind;

fn enabled(trigger_tokens: u64) -> CompactionConfig {
    CompactionConfig {
        mode: CompactionMode::Summary,
        trigger_tokens: Some(trigger_tokens),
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

fn summary_tool_protocol_guard(request: &RecordedRequest) -> Result<(), String> {
    let body = request.body_json();
    let has_tool_history = body["messages"].as_array().is_some_and(|messages| {
        messages.iter().any(|message| {
            message.get("tool_calls").is_some()
                || message.get("tool_call_id").is_some()
                || message["content"].as_array().is_some_and(|blocks| {
                    blocks.iter().any(|block| {
                        matches!(block["type"].as_str(), Some("tool_use" | "tool_result"))
                    })
                })
        })
    });
    if has_tool_history
        && body["tools"]
            .as_array()
            .is_none_or(|tools| tools.is_empty())
    {
        return Err("tool history requires the run's tool definitions".into());
    }
    match body.get("tool_choice") {
        Some(value) if value == "none" || value == &json!({"type": "none"}) => Ok(()),
        _ => Err("context compaction requires tool_choice none".into()),
    }
}

fn assert_complete_tool_pairs(messages: &[Message]) {
    let mut pending = HashSet::new();
    for message in messages {
        match message.role {
            Role::Assistant => {
                assert!(pending.is_empty(), "orphan tool results before assistant");
                for block in &message.content {
                    if let ContentBlock::ToolCall { id, .. } = block {
                        assert!(pending.insert(id.clone()), "duplicate tool call {id}");
                    }
                }
            }
            Role::ToolResult => {
                let id = message.tool_call_id.as_ref().expect("tool result id");
                assert!(pending.remove(id), "orphan tool result {id}");
            }
            Role::User => assert!(pending.is_empty(), "tool call without result"),
        }
    }
    assert!(pending.is_empty(), "unanswered tool calls at history end");
}

#[tokio::test]
async fn default_off_preserves_requests_events_and_session() {
    let dir = tempfile::tempdir().unwrap();
    let mut config = base_config(dir.path().canonicalize().unwrap());
    config.session = Some(SessionLog::open(&dir.path().join("session")).unwrap());
    let provider = ScriptedProvider::new(vec![
        large_tool_turn(1),
        large_tool_turn(2),
        large_tool_turn(3),
        large_tool_turn(4),
        assistant_text("done", StopReason::Stop),
    ]);
    let mut sink = MemorySink::default();

    assert_eq!(run(config, &provider, &mut sink).await.unwrap(), 0);

    assert!(compaction_events(&sink).is_empty());
    assert!(provider
        .recorded()
        .iter()
        .all(|request| request.kind == RequestKind::AgentTurn));
    let mut expected = vec!["session", "agent_start"];
    for _ in 0..4 {
        expected.extend([
            "turn_start",
            "message_start",
            "message_end",
            "tool_execution_start",
            "tool_execution_end",
            "turn_end",
        ]);
    }
    expected.extend([
        "turn_start",
        "message_start",
        "message_end",
        "turn_end",
        "agent_end",
    ]);
    assert_eq!(event_types(&sink), expected);
    assert_eq!(session_messages(dir.path()).len(), 10);
}

#[tokio::test]
async fn below_absolute_threshold_does_not_call_the_summary_provider() {
    let dir = tempfile::tempdir().unwrap();
    let mut config = base_config(dir.path().canonicalize().unwrap());
    config.compaction = enabled(u64::MAX);
    config.compaction.keep_turns = 1;
    let provider = ScriptedProvider::new(vec![
        large_tool_turn(1),
        large_tool_turn(2),
        assistant_text("done", StopReason::Stop),
    ]);
    let mut sink = MemorySink::default();

    assert_eq!(run(config, &provider, &mut sink).await.unwrap(), 0);
    assert_eq!(provider.recorded().len(), 3);
    assert!(compaction_events(&sink).is_empty());
}

#[tokio::test]
async fn applies_one_summary_and_preserves_instruction_recent_group_and_audit() {
    let dir = tempfile::tempdir().unwrap();
    let mut config = base_config(dir.path().canonicalize().unwrap());
    config.system_prompt = "system + skill bytes\n逐值保留".into();
    config.instruction = "initial instruction 逐值保留".into();
    config.thinking = Some("high".into());
    config.tools = vec![ToolKind::Read];
    config.session = Some(SessionLog::open(&dir.path().join("session")).unwrap());
    config.compaction = enabled(1);
    config.compaction.keep_turns = 1;

    let first = large_tool_turn(1);
    let second = large_tool_turn(2);
    let expected_second = second.clone();
    let provider = ScriptedProvider::new(vec![
        first,
        second,
        valid_summary(),
        assistant_text("done", StopReason::Stop),
    ]);
    let mut sink = MemorySink::default();

    assert_eq!(run(config, &provider, &mut sink).await.unwrap(), 0);

    let requests = provider.recorded();
    assert_eq!(requests.len(), 4);
    assert_eq!(requests[2].kind, RequestKind::ContextCompaction);
    assert_eq!(requests[2].model, "stub");
    assert_eq!(requests[2].thinking.as_deref(), Some("high"));
    assert_eq!(requests[2].tool_names, ["read"]);
    assert!(requests[2]
        .system
        .starts_with("system + skill bytes\n逐值保留"));
    assert!(requests[2].system.contains("## Decisions"));
    assert!(requests[2].system.contains("## Tool Evidence"));
    assert!(requests[2].system.contains("Do not copy secrets"));
    assert_eq!(requests[0].system, "system + skill bytes\n逐值保留");
    assert_eq!(requests[1].system, "system + skill bytes\n逐值保留");
    assert_eq!(requests[3].system, "system + skill bytes\n逐值保留");

    let final_history = &requests[3].messages;
    assert_eq!(final_history.len(), 4);
    assert_eq!(
        final_history[0],
        Message::user("initial instruction 逐值保留".into())
    );
    assert_eq!(final_history[1], Message::user(VALID_SUMMARY.into()));
    assert_eq!(final_history[2], expected_second);
    assert_eq!(final_history[3].role, Role::ToolResult);
    assert_eq!(final_history[3].tool_call_id.as_deref(), Some("call-2"));
    assert_complete_tool_pairs(final_history);

    let session = session_messages(dir.path());
    assert_eq!(session.len(), 7);
    assert_eq!(session[0], final_history[0]);
    assert_eq!(session[3], final_history[2]);
    assert_eq!(session[4], final_history[3]);
    assert_eq!(session[5], final_history[1]);
    assert_eq!(session[6].role, Role::Assistant);

    let events = compaction_events(&sink);
    assert_eq!(events.len(), 1);
    let event = events[0];
    assert_eq!(event.compaction_id, 1);
    assert_eq!(event.previous_compaction_id, None);
    assert_eq!(event.status, ContextCompactionStatus::Applied);
    assert_eq!(event.strategy, ContextCompactionStrategy::Summary);
    assert_eq!(event.token_basis, ContextCompactionTokenBasis::Estimated);
    assert!(event.before_tokens > event.after_tokens);
    assert_eq!(event.observed_before_tokens, Some(0));
    assert_eq!(event.compacted_through_turn, 1);
    assert_eq!(event.kept_turns, 1);
    assert_eq!(event.summary.as_deref(), Some(VALID_SUMMARY));
    assert_eq!(event.summary_usage, valid_summary().usage);
    assert_eq!(event.error, None);
    assert_eq!(
        sink.events
            .iter()
            .filter(|event| matches!(event, Event::TurnStart(_)))
            .count(),
        3,
        "the summary call must not consume a turn"
    );
    assert_eq!(
        sink.events
            .iter()
            .filter(|event| matches!(event, Event::MessageEnd(_)))
            .count(),
        3,
        "the summary must not forge a message_end"
    );
}

#[tokio::test]
async fn cache_read_is_part_of_pressure_and_uses_the_same_estimated_event_basis() {
    let dir = tempfile::tempdir().unwrap();
    let mut config = base_config(dir.path().canonicalize().unwrap());
    config.compaction = enabled(500);
    config.compaction.keep_turns = 1;
    let mut second = large_tool_turn(2);
    second.usage = Some(Usage {
        input: 1,
        output: 0,
        cache_read: 600,
    });
    let provider = ScriptedProvider::new(vec![
        large_tool_turn(1),
        second,
        valid_summary(),
        assistant_text("done", StopReason::Stop),
    ]);
    let mut sink = MemorySink::default();

    assert_eq!(run(config, &provider, &mut sink).await.unwrap(), 0);
    let events = compaction_events(&sink);
    assert_eq!(events.len(), 1, "input-only pressure would not trigger");
    assert_eq!(events[0].observed_before_tokens, Some(601));
    assert!(events[0].before_tokens < 500);
    assert!(events[0].after_tokens < events[0].before_tokens);
    assert_eq!(
        events[0].token_basis,
        ContextCompactionTokenBasis::Estimated
    );
}

#[tokio::test]
async fn trailing_continuation_notice_and_recent_turn_are_deeply_preserved() {
    let dir = tempfile::tempdir().unwrap();
    let mut config = base_config(dir.path().canonicalize().unwrap());
    config.session = Some(SessionLog::open(&dir.path().join("session")).unwrap());
    config.compaction = enabled(1);
    config.compaction.keep_turns = 1;
    let mut truncated = assistant_text(
        &format!("partial {}", "long continuation context ".repeat(20)),
        StopReason::Length,
    );
    truncated.usage = Some(Usage::default());
    let provider = ScriptedProvider::new(vec![
        large_tool_turn(1),
        truncated,
        valid_summary(),
        assistant_text("done", StopReason::Stop),
    ]);
    let mut sink = MemorySink::default();

    assert_eq!(run(config, &provider, &mut sink).await.unwrap(), 0);
    let requests = provider.recorded();
    let final_history = &requests[3].messages;
    let session = session_messages(dir.path());
    assert_eq!(final_history.len(), 4);
    assert_eq!(final_history[2], session[3]);
    assert_eq!(final_history[3], session[4]);
    assert_eq!(final_history[3].role, Role::User);
    assert!(matches!(
        &final_history[3].content[0],
        ContentBlock::Text { text } if text.contains("NOT executed")
    ));
    assert_eq!(session[5], Message::user(VALID_SUMMARY.into()));
}

#[tokio::test]
async fn forty_five_turn_synthetic_history_reuses_one_summary_without_orphans() {
    let dir = tempfile::tempdir().unwrap();
    let mut config = base_config(dir.path().canonicalize().unwrap());
    config.compaction = enabled(1);
    let mut responses = Vec::new();
    for turn in 1..=44 {
        let mut message = large_tool_turn(turn);
        if turn % 5 == 0 {
            message.content.push(ContentBlock::ToolCall {
                id: format!("call-{turn}-b"),
                name: "read".into(),
                arguments: serde_json::json!({"path": "second-missing.txt"}),
            });
        }
        responses.push(message);
        if turn >= 4 {
            responses.push(valid_summary());
        }
    }
    responses.push(assistant_text("done", StopReason::Stop));
    let provider = ScriptedProvider::new(responses);
    let mut sink = MemorySink::default();

    assert_eq!(run(config, &provider, &mut sink).await.unwrap(), 0);

    let requests = provider.recorded();
    assert_eq!(requests.len(), 86);
    assert_eq!(
        requests
            .iter()
            .filter(|request| request.kind == RequestKind::AgentTurn)
            .count(),
        45
    );
    let events = compaction_events(&sink);
    assert_eq!(events.len(), 41);
    assert_eq!(events.last().unwrap().compaction_id, 41);
    assert_eq!(events.last().unwrap().previous_compaction_id, Some(40));
    assert_eq!(events.last().unwrap().compacted_through_turn, 41);
    assert!(events.iter().all(|event| event.kept_turns == 3));

    let second_summary = &requests[6];
    assert_eq!(second_summary.kind, RequestKind::ContextCompaction);
    assert_eq!(
        second_summary
            .messages
            .iter()
            .filter(|message| {
                matches!(&message.content[..], [ContentBlock::Text { text }] if text == VALID_SUMMARY)
            })
            .count(),
        1,
        "the previous summary is merged once, not accumulated as a chain"
    );
    let final_history = &requests.last().unwrap().messages;
    assert_eq!(final_history[0].role, Role::User);
    assert_eq!(final_history[1], Message::user(VALID_SUMMARY.into()));
    assert_eq!(
        final_history
            .iter()
            .filter(|message| message.role == Role::Assistant)
            .count(),
        3,
        "only the latest three complete assistant groups remain"
    );
    assert_complete_tool_pairs(final_history);
    for request in requests
        .iter()
        .filter(|request| request.kind == RequestKind::AgentTurn)
    {
        assert_complete_tool_pairs(&request.messages);
    }
}

fn openai_sse(chunks: &[Value]) -> String {
    let mut body = String::new();
    for chunk in chunks {
        body.push_str(&format!("data: {chunk}\n\n"));
    }
    body.push_str("data: [DONE]\n\n");
    body
}

fn openai_tool_response(id: &str, text: &str) -> String {
    openai_sse(&[
        json!({"choices": [{
            "delta": {
                "content": text,
                "tool_calls": [{
                    "index": 0,
                    "id": id,
                    "type": "function",
                    "function": {
                        "name": "read",
                        "arguments": json!({"path": format!("missing-{id}.txt")}).to_string(),
                    }
                }]
            },
            "finish_reason": null
        }]}),
        json!({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}),
        json!({"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 10}}),
    ])
}

fn openai_text_response(text: &str) -> String {
    openai_sse(&[
        json!({"choices": [{"delta": {"content": text}, "finish_reason": "stop"}]}),
        json!({"choices": [], "usage": {
            "prompt_tokens": 80,
            "completion_tokens": 20,
            "prompt_tokens_details": {"cached_tokens": 10}
        }}),
    ])
}

fn openai_reasoning_summary_response() -> String {
    openai_sse(&[
        json!({"choices": [{"delta": {
            "reasoning_content": "summary-hidden-openai-reasoning",
            "content": VALID_SUMMARY
        }, "finish_reason": "stop"}]}),
        json!({"choices": [], "usage": {
            "prompt_tokens": 80,
            "completion_tokens": 20,
            "prompt_tokens_details": {"cached_tokens": 10}
        }}),
    ])
}

#[tokio::test]
async fn openai_wire_after_compaction_keeps_only_complete_recent_tool_group() {
    let long = "long OpenAI context ".repeat(40);
    let server = MockServer::start(vec![
        MockResponse::sse(openai_tool_response("call-1", &long)),
        MockResponse::sse(openai_tool_response("call-2", &long)),
        MockResponse::sse(openai_reasoning_summary_response())
            .with_guard(summary_tool_protocol_guard),
        MockResponse::sse(openai_text_response("done")),
    ])
    .await;
    let provider =
        OpenAiCompatProvider::new("gateway".into(), server.url.clone(), "sk-test".into()).unwrap();
    let dir = tempfile::tempdir().unwrap();
    let mut config = base_config(dir.path().canonicalize().unwrap());
    config.provider_name = "gateway".into();
    config.model = "kimi-k2.6".into();
    config.thinking = Some("high".into());
    config.tools = vec![ToolKind::Read];
    config.compaction = enabled(1);
    config.compaction.keep_turns = 1;
    let mut sink = MemorySink::default();

    assert_eq!(run(config, &provider, &mut sink).await.unwrap(), 0);
    let events = compaction_events(&sink);
    assert_eq!(events.len(), 1);
    assert_eq!(events[0].status, ContextCompactionStatus::Applied);
    assert_eq!(events[0].summary.as_deref(), Some(VALID_SUMMARY));
    assert_eq!(
        events[0].summary_usage,
        Some(Usage {
            input: 70,
            output: 20,
            cache_read: 10,
        })
    );
    assert!(!serde_json::to_string(events[0])
        .unwrap()
        .contains("summary-hidden-openai-reasoning"));
    let recorded = server.recorded();
    assert_eq!(recorded.len(), 4);
    let summary = recorded[2].body_json();
    assert_eq!(summary["tools"][0]["type"], "function");
    assert_eq!(summary["tools"][0]["function"]["name"], "read");
    assert_eq!(summary["tool_choice"], "none");
    assert_eq!(summary["reasoning_effort"], "high");
    assert_eq!(summary["messages"][2]["tool_calls"][0]["id"], "call-1");
    assert_eq!(summary["messages"][3]["tool_call_id"], "call-1");
    for (index, request) in recorded.iter().enumerate() {
        if index != 2 {
            assert!(request.body_json().get("tool_choice").is_none());
        }
    }

    let final_body = recorded[3].body_json();
    let messages = final_body["messages"].as_array().unwrap();
    assert_eq!(messages.len(), 5);
    assert_eq!(messages[1]["role"], "user");
    assert_eq!(messages[2]["content"], VALID_SUMMARY);
    assert_eq!(messages[3]["tool_calls"][0]["id"], "call-2");
    assert_eq!(messages[4]["role"], "tool");
    assert_eq!(messages[4]["tool_call_id"], "call-2");
    assert!(!final_body.to_string().contains("call-1"));
    assert!(!final_body
        .to_string()
        .contains("summary-hidden-openai-reasoning"));
}

fn anthropic_sse(events: &[Value]) -> String {
    events
        .iter()
        .map(|event| format!("data: {event}\n\n"))
        .collect()
}

fn anthropic_signed_tool_response(id: &str, label: &str) -> String {
    anthropic_sse(&[
        json!({"type": "message_start", "message": {"usage": {"input_tokens": 5}}}),
        json!({"type": "content_block_start", "index": 0,
            "content_block": {"type": "thinking", "thinking": ""}}),
        json!({"type": "content_block_delta", "index": 0,
            "delta": {"type": "thinking_delta", "thinking": format!("thinking-{label}")}}),
        json!({"type": "content_block_delta", "index": 0,
            "delta": {"type": "signature_delta", "signature": format!("signature-{label}")}}),
        json!({"type": "content_block_stop", "index": 0}),
        json!({"type": "content_block_start", "index": 1,
            "content_block": {"type": "redacted_thinking", "data": format!("redacted-{label}")}}),
        json!({"type": "content_block_stop", "index": 1}),
        json!({"type": "content_block_start", "index": 2,
            "content_block": {"type": "text", "text": "long Anthropic context ".repeat(40)}}),
        json!({"type": "content_block_stop", "index": 2}),
        json!({"type": "content_block_start", "index": 3,
            "content_block": {"type": "tool_use", "id": id, "name": "read",
                "input": {"path": format!("missing-{id}.txt")}}}),
        json!({"type": "content_block_stop", "index": 3}),
        json!({"type": "message_delta", "delta": {"stop_reason": "tool_use"},
            "usage": {"output_tokens": 9}}),
        json!({"type": "message_stop"}),
    ])
}

fn anthropic_text_response(text: &str) -> String {
    anthropic_sse(&[
        json!({"type": "message_start", "message": {"usage": {
            "input_tokens": 50,
            "cache_read_input_tokens": 10
        }}}),
        json!({"type": "content_block_start", "index": 0,
            "content_block": {"type": "text", "text": text}}),
        json!({"type": "message_delta", "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 20}}),
        json!({"type": "message_stop"}),
    ])
}

fn anthropic_reasoning_summary_response() -> String {
    anthropic_sse(&[
        json!({"type": "message_start", "message": {"usage": {
            "input_tokens": 50,
            "cache_read_input_tokens": 10
        }}}),
        json!({"type": "content_block_start", "index": 0,
            "content_block": {"type": "thinking", "thinking": ""}}),
        json!({"type": "content_block_delta", "index": 0,
            "delta": {"type": "thinking_delta", "thinking": "summary-hidden-anthropic-thinking"}}),
        json!({"type": "content_block_delta", "index": 0,
            "delta": {"type": "signature_delta", "signature": "summary-hidden-anthropic-signature"}}),
        json!({"type": "content_block_stop", "index": 0}),
        json!({"type": "content_block_start", "index": 1,
            "content_block": {"type": "redacted_thinking", "data": "summary-hidden-redacted"}}),
        json!({"type": "content_block_stop", "index": 1}),
        json!({"type": "content_block_start", "index": 2,
            "content_block": {"type": "text", "text": VALID_SUMMARY}}),
        json!({"type": "content_block_stop", "index": 2}),
        json!({"type": "message_delta", "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 20}}),
        json!({"type": "message_stop"}),
    ])
}

#[tokio::test]
async fn anthropic_wire_after_compaction_preserves_recent_signed_thinking_and_tool_pair() {
    let server = MockServer::start(vec![
        MockResponse::sse(anthropic_signed_tool_response("call-1", "old")),
        MockResponse::sse(anthropic_signed_tool_response("call-2", "recent")),
        MockResponse::sse(anthropic_reasoning_summary_response())
            .with_guard(summary_tool_protocol_guard),
        MockResponse::sse(anthropic_text_response("done")),
    ])
    .await;
    let provider = AnthropicProvider::new(
        "anthropic".into(),
        server.url.clone(),
        "sk-ant-test".into(),
        "2023-06-01".into(),
        Some(8192),
        BTreeMap::from([("high".into(), 4096)]),
    )
    .unwrap();
    let dir = tempfile::tempdir().unwrap();
    let mut config = base_config(dir.path().canonicalize().unwrap());
    config.provider_name = "anthropic".into();
    config.model = "claude-sonnet".into();
    config.thinking = Some("high".into());
    config.tools = vec![ToolKind::Read];
    config.compaction = enabled(1);
    config.compaction.keep_turns = 1;
    let mut sink = MemorySink::default();

    assert_eq!(run(config, &provider, &mut sink).await.unwrap(), 0);
    let events = compaction_events(&sink);
    assert_eq!(events.len(), 1);
    assert_eq!(events[0].status, ContextCompactionStatus::Applied);
    assert_eq!(events[0].summary.as_deref(), Some(VALID_SUMMARY));
    assert_eq!(
        events[0].summary_usage,
        Some(Usage {
            input: 50,
            output: 20,
            cache_read: 10,
        })
    );
    let public_event = serde_json::to_string(events[0]).unwrap();
    for hidden in [
        "summary-hidden-anthropic-thinking",
        "summary-hidden-anthropic-signature",
        "summary-hidden-redacted",
    ] {
        assert!(!public_event.contains(hidden), "leaked {hidden}");
    }
    let recorded = server.recorded();
    assert_eq!(recorded.len(), 4);
    let summary = recorded[2].body_json();
    assert_eq!(summary["tools"][0]["name"], "read");
    assert!(summary["tools"][0]["input_schema"].is_object());
    assert_eq!(summary["tool_choice"], json!({"type": "none"}));
    assert_eq!(summary["thinking"]["budget_tokens"], 4096);
    assert!(summary["system"]
        .as_str()
        .unwrap_or_default()
        .starts_with("test system prompt"));
    for (index, request) in recorded.iter().enumerate() {
        if index != 2 {
            assert!(request.body_json().get("tool_choice").is_none());
        }
    }

    let final_body = recorded[3].body_json();
    assert_eq!(final_body["system"], "test system prompt");
    let messages = final_body["messages"].as_array().unwrap();
    assert_eq!(messages.len(), 4);
    assert_eq!(messages[1]["content"], VALID_SUMMARY);
    let recent = messages[2]["content"].as_array().unwrap();
    assert_eq!(recent[0]["thinking"], "thinking-recent");
    assert_eq!(recent[0]["signature"], "signature-recent");
    assert_eq!(recent[1]["data"], "redacted-recent");
    assert_eq!(recent[3]["type"], "tool_use");
    assert_eq!(recent[3]["id"], "call-2");
    assert_eq!(messages[3]["content"][0]["type"], "tool_result");
    assert_eq!(messages[3]["content"][0]["tool_use_id"], "call-2");
    let wire = final_body.to_string();
    assert!(!wire.contains("thinking-old"));
    assert!(!wire.contains("signature-old"));
    assert!(!wire.contains("redacted-old"));
    assert!(!wire.contains("summary-hidden-anthropic-thinking"));
    assert!(!wire.contains("summary-hidden-anthropic-signature"));
    assert!(!wire.contains("summary-hidden-redacted"));
}
