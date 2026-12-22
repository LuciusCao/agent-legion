//! Agent-loop ownership of private image bytes and cumulative media budgets.

use std::collections::VecDeque;
use std::io::Cursor;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use velites::agent::{run, AgentConfig};
use velites::budget::Budget;
use velites::cancel::CancelToken;
use velites::events::{
    ContentBlock, Event, MemorySink, Message, Role, StopReason, ToolExecutionEndEvent,
};
use velites::provider::{CompletionRequest, Provider, ProviderError};
use velites::session::SessionLog;
use velites::tools::read_media::MAX_IMAGE_BYTES;
use velites::tools::ToolKind;

struct ScriptedProvider {
    responses: Mutex<VecDeque<Message>>,
    requests: Mutex<Vec<Vec<Message>>>,
}

impl ScriptedProvider {
    fn new(responses: Vec<Message>) -> Self {
        Self {
            responses: Mutex::new(responses.into()),
            requests: Mutex::new(Vec::new()),
        }
    }

    fn requests(&self) -> Vec<Vec<Message>> {
        self.requests.lock().unwrap().clone()
    }
}

impl Provider for ScriptedProvider {
    async fn complete(&self, req: &CompletionRequest<'_>) -> Result<Message, ProviderError> {
        self.requests.lock().unwrap().push(req.messages.to_vec());
        self.responses
            .lock()
            .unwrap()
            .pop_front()
            .ok_or_else(|| ProviderError::Fixture("script exhausted".into()))
    }
}

fn config(cwd: PathBuf) -> AgentConfig {
    AgentConfig {
        name: Some("image-test".into()),
        provider_name: "stub".into(),
        model: "stub".into(),
        thinking: None,
        system_prompt: String::new(),
        instruction: "inspect contact sheets".into(),
        tools: vec![ToolKind::ReadMedia],
        budget: Budget::new(None, None, std::time::Duration::from_secs(600)),
        require_output: Vec::new(),
        session: None,
        cwd,
        read_roots: Vec::new(),
        skill_dirs: Vec::new(),
        sandbox: None,
        cancel: CancelToken::default(),
        compaction: Default::default(),
    }
}

fn tool_call(id: &str) -> Message {
    let mut message = Message::bare(
        Role::Assistant,
        vec![ContentBlock::ToolCall {
            id: id.into(),
            name: "read_media".into(),
            arguments: serde_json::json!({"path": "contact.png"}),
        }],
    );
    message.stop_reason = Some(StopReason::ToolUse);
    message
}

fn stop() -> Message {
    let mut message = Message::bare(
        Role::Assistant,
        vec![ContentBlock::Text {
            text: "{\"mapping\":[],\"uncertainty\":\"insufficient evidence\"}".into(),
        }],
    );
    message.stop_reason = Some(StopReason::Stop);
    message
}

fn write_png(path: &Path, width: u32, height: u32, noise: bool) -> u64 {
    let mut state = 0x1234_5678u32;
    let image = image::RgbImage::from_fn(width, height, |x, y| {
        if noise {
            state = state.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            image::Rgb([state as u8, (state >> 8) as u8, (state >> 16) as u8])
        } else if (x + y) % 2 == 0 {
            image::Rgb([220, 30, 40])
        } else {
            image::Rgb([20, 60, 210])
        }
    });
    let mut encoded = Cursor::new(Vec::new());
    image::DynamicImage::ImageRgb8(image)
        .write_to(&mut encoded, image::ImageFormat::Png)
        .unwrap();
    let bytes = encoded.into_inner();
    std::fs::write(path, &bytes).unwrap();
    bytes.len() as u64
}

fn tool_ends(sink: &MemorySink) -> Vec<&ToolExecutionEndEvent> {
    sink.events
        .iter()
        .filter_map(|event| match event {
            Event::ToolExecutionEnd(event) => Some(event),
            _ => None,
        })
        .collect()
}

#[tokio::test]
async fn provider_history_keeps_bytes_while_events_and_session_stay_metadata_only() {
    let dir = tempfile::tempdir().unwrap();
    let byte_size = write_png(&dir.path().join("contact.png"), 3, 2, false);
    let mut config = config(dir.path().canonicalize().unwrap());
    config.session = Some(SessionLog::open(&dir.path().join("session")).unwrap());
    let provider = ScriptedProvider::new(vec![tool_call("c1"), stop()]);
    let mut sink = MemorySink::default();

    assert_eq!(run(config, &provider, &mut sink).await.unwrap(), 0);
    let requests = provider.requests();
    assert_eq!(requests.len(), 2);
    let result = requests[1].last().unwrap();
    assert!(result
        .content
        .iter()
        .any(|block| matches!(block, ContentBlock::Image { bytes: Some(_), .. })));
    let ends = tool_ends(&sink);
    assert_eq!(ends.len(), 1);
    assert_eq!(ends[0].output_bytes, byte_size);

    let public_events = serde_json::to_string(&sink.events).unwrap();
    assert!(public_events.contains("\"mediaType\":\"image/png\""));
    assert!(public_events.contains("\"path\":\"contact.png\""));
    assert!(!public_events.contains("base64"));
    assert!(!public_events.contains("\"bytes\""));
    let session = std::fs::read_to_string(dir.path().join("session/session.jsonl")).unwrap();
    assert!(session.contains("\"mediaType\":\"image/png\""));
    assert!(!session.contains("base64"));
    assert!(!session.contains("\"bytes\""));
}

#[tokio::test]
async fn fifth_large_image_fails_run_budget_before_entering_provider_history() {
    let dir = tempfile::tempdir().unwrap();
    let byte_size = write_png(&dir.path().join("contact.png"), 1_200, 1_200, true);
    assert!(byte_size > 4 * 1024 * 1024, "fixture: {byte_size}");
    assert!(byte_size <= MAX_IMAGE_BYTES, "fixture: {byte_size}");
    let config = config(dir.path().canonicalize().unwrap());
    let provider = ScriptedProvider::new(vec![
        tool_call("c1"),
        tool_call("c2"),
        tool_call("c3"),
        tool_call("c4"),
        tool_call("c5"),
        stop(),
    ]);
    let mut sink = MemorySink::default();

    assert_eq!(run(config, &provider, &mut sink).await.unwrap(), 0);
    let ends = tool_ends(&sink);
    assert_eq!(ends.len(), 5);
    assert!(ends[..4].iter().all(|event| !event.is_error));
    assert!(ends[4].is_error);
    assert!(ends[4]
        .result
        .content
        .iter()
        .all(|block| !matches!(block, ContentBlock::Image { .. })));

    let requests = provider.requests();
    assert_eq!(requests.len(), 6);
    for request in requests.iter().take(5).skip(1) {
        assert!(request
            .last()
            .unwrap()
            .content
            .iter()
            .any(|block| matches!(block, ContentBlock::Image { bytes: Some(_), .. })));
    }
    let rejected = requests[5].last().unwrap();
    assert!(rejected.is_error.unwrap());
    assert!(rejected
        .content
        .iter()
        .all(|block| !matches!(block, ContentBlock::Image { .. })));
    assert!(rejected.content.iter().any(|block| matches!(
        block,
        ContentBlock::Text { text } if text.contains("run cumulative original-byte budget")
    )));
    let public_events = serde_json::to_string(&sink.events).unwrap();
    assert!(!public_events.contains("base64"));
}
