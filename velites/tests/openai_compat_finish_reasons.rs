//! Terminal OpenAI-compatible finish reasons through the real CLI and a local
//! SSE server. No external model calls: `sensitive` is deterministic, must not
//! retry, and retains its terminal events with or without an output contract.

#[allow(dead_code)]
mod common;

use common::{MockResponse, MockServer};
use serde_json::{json, Value};
use std::path::Path;
use std::process::{Command, Output};

fn sensitive_body() -> String {
    let chunk =
        json!({"choices": [{"delta": {"content": "blocked"}, "finish_reason": "sensitive"}]});
    format!("data: {chunk}\n\ndata: [DONE]\n\n")
}

fn write_registry(dir: &Path, server: &MockServer) -> std::path::PathBuf {
    let path = dir.join("models.json");
    let registry = json!({
        "providers": {
            "test": {
                "api": "openai-completions",
                "baseUrl": server.url,
                "apiKey": "test-only",
                "models": [{"id": "test-model"}]
            }
        }
    });
    std::fs::write(&path, serde_json::to_vec(&registry).unwrap()).unwrap();
    use std::os::unix::fs::PermissionsExt;
    std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).unwrap();
    path
}

fn run_sensitive_cli(dir: &Path, registry: &Path, require_output: bool) -> Output {
    let mut args: Vec<String> = vec![
        "--mode".into(),
        "json".into(),
        "--name".into(),
        "sensitive-finish-reason".into(),
        "--provider".into(),
        "test".into(),
        "--model".into(),
        "test-model".into(),
        "--tools".into(),
        "read".into(),
        "--no-sandbox".into(),
        "--max-retries".into(),
        "3".into(),
    ];
    if require_output {
        args.extend(["--require-output".into(), "result.json".into()]);
    }
    args.push("say done".into());
    Command::new(env!("CARGO_BIN_EXE_velites"))
        .args(args)
        .current_dir(dir)
        .env("VELITES_MODELS_PATH", registry)
        .output()
        .expect("failed to spawn velites")
}

fn parse_events(stdout: &[u8]) -> Vec<Value> {
    String::from_utf8_lossy(stdout)
        .lines()
        .filter(|line| !line.trim().is_empty())
        .map(|line| serde_json::from_str(line).expect("each stdout line must be valid JSON"))
        .collect()
}

fn assert_sensitive_terminal(output: &Output, events: &[Value], requests: usize, exit_code: i32) {
    assert_eq!(output.status.code(), Some(exit_code));
    assert_eq!(
        output.stderr, b"",
        "deterministic sensitive finish must not emit retry diagnostics"
    );
    assert_eq!(requests, 1, "sensitive finish reason must not be retried");
    assert!(!events
        .iter()
        .any(|event| event["type"] == "auto_retry_start"));

    let expected = "provider call failed: unexpected finish_reason `sensitive`";
    let message_ends: Vec<&Value> = events
        .iter()
        .filter(|event| event["type"] == "message_end")
        .collect();
    assert_eq!(message_ends.len(), 1);
    assert_eq!(message_ends[0]["message"]["role"], "assistant");
    assert_eq!(message_ends[0]["message"]["stopReason"], "error");
    assert_eq!(message_ends[0]["message"]["errorMessage"], expected);
    let agent_end = events.last().expect("agent_end must be present");
    assert_eq!(agent_end["type"], "agent_end");
    assert_eq!(agent_end["error"], expected);
    assert!(agent_end.get("reason").is_none());
}

async fn run_sensitive(require_output: bool) -> (Output, Vec<Value>, usize) {
    let server = MockServer::start(vec![MockResponse::sse(sensitive_body())]).await;
    let dir = tempfile::tempdir().unwrap();
    let registry = write_registry(dir.path(), &server);
    let output = tokio::task::spawn_blocking({
        let registry = registry.clone();
        move || run_sensitive_cli(dir.path(), &registry, require_output)
    })
    .await
    .unwrap();
    let events = parse_events(&output.stdout);
    let requests = server.recorded().len();
    (output, events, requests)
}

#[tokio::test]
async fn sensitive_finish_reason_without_required_output_exits_zero_with_terminal_events() {
    let (output, events, requests) = run_sensitive(false).await;
    assert_sensitive_terminal(&output, &events, requests, 0);
}

#[tokio::test]
async fn sensitive_finish_reason_with_missing_required_output_exits_one_with_terminal_events() {
    let (output, events, requests) = run_sensitive(true).await;
    assert_sensitive_terminal(&output, &events, requests, 1);
}
