//! Per-call output cap on the OpenAI-compatible wire (#952 / #1093 / #771):
//! explicit CLI and registry default resolution plus request field selection.
//! Split out of `openai_compat.rs` (past the 800-line test-file threshold) by
//! topic; the original provider cases moved over unchanged. No real LLM calls.

#[allow(dead_code)]
mod common;

use common::{MockResponse, MockServer};
use serde_json::{json, Value};
use std::process::Command;
use velites::events::Message;
use velites::models::OutputTokensParam;
use velites::provider::openai_compat::OpenAiCompatProvider;
use velites::provider::{CompletionRequest, Provider};

fn provider(server: &MockServer) -> OpenAiCompatProvider {
    OpenAiCompatProvider::new("gateway".into(), server.url.clone(), "sk-test".into()).unwrap()
}

fn request(messages: &[Message]) -> CompletionRequest<'_> {
    CompletionRequest {
        model: "kimi-k2.6",
        system: "You are a test agent.",
        messages,
        tools: &[],
        thinking: None,
    }
}

/// A one-chunk SSE body that ends the turn immediately.
fn stop_body() -> String {
    let chunk: Value = json!({"choices": [{"delta": {}, "finish_reason": "stop"}]});
    format!("data: {chunk}\n\ndata: [DONE]\n\n")
}

async fn run_cli(server: &MockServer, model: Value, cli_cap: Option<u64>) {
    let dir = tempfile::tempdir().unwrap();
    let registry_path = dir.path().join("models.json");
    let registry = json!({
        "providers": {
            "test": {
                "api": "openai-completions",
                "baseUrl": server.url,
                "apiKey": "test-only",
                "models": [model]
            }
        }
    });
    std::fs::write(&registry_path, serde_json::to_vec(&registry).unwrap()).unwrap();

    let mut args = vec![
        "--provider".into(),
        "test".into(),
        "--model".into(),
        "test-model".into(),
        "--tools".into(),
        "read".into(),
        "--no-sandbox".into(),
        "--max-retries".into(),
        "0".into(),
    ];
    if let Some(cap) = cli_cap {
        args.extend(["--max-output-tokens".into(), cap.to_string()]);
    }
    args.push("say done".into());

    let output = tokio::task::spawn_blocking(move || {
        Command::new(env!("CARGO_BIN_EXE_velites"))
            .args(args)
            .current_dir(dir.path())
            .env("VELITES_MODELS_PATH", registry_path)
            .output()
            .expect("failed to spawn velites")
    })
    .await
    .unwrap();
    assert!(
        output.status.success(),
        "stdout: {}\nstderr: {}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
}

#[tokio::test]
async fn max_output_tokens_is_sent_as_max_tokens() {
    // #952: --max-output-tokens rides the wire as the per-call `max_tokens`.
    let server = MockServer::start(vec![MockResponse::sse(stop_body())]).await;

    let messages = vec![Message::user("hi".into())];
    provider(&server)
        .with_max_output_tokens(Some(32000))
        .complete(&request(&messages))
        .await
        .unwrap();

    let sent = server.recorded()[0].body_json();
    assert_eq!(sent["max_tokens"], 32000);
    assert!(sent.get("max_completion_tokens").is_none());
}

#[tokio::test]
async fn reasoning_model_sends_cap_as_max_completion_tokens() {
    // #1093: OpenAI reasoning models (o-series) reject `max_tokens`; a
    // registry declaring `outputTokensParam: max_completion_tokens` moves
    // the cap to that field and never sends both.
    let server = MockServer::start(vec![MockResponse::sse(stop_body())]).await;

    let messages = vec![Message::user("hi".into())];
    let mut req = request(&messages);
    req.model = "o3-mini";
    req.thinking = Some("high");
    provider(&server)
        .with_max_output_tokens(Some(32000))
        .with_output_tokens_param(OutputTokensParam::MaxCompletionTokens)
        .complete(&req)
        .await
        .unwrap();

    let sent = server.recorded()[0].body_json();
    assert_eq!(sent["max_completion_tokens"], 32000);
    assert!(sent.get("max_tokens").is_none());
    assert_eq!(sent["reasoning_effort"], "high");
}

#[tokio::test]
async fn output_tokens_param_without_cap_sends_neither_field() {
    // #1093: the declaration only picks the field; without a cap the wire
    // shape stays the historical one (no cap field at all).
    let server = MockServer::start(vec![MockResponse::sse(stop_body())]).await;

    let messages = vec![Message::user("hi".into())];
    provider(&server)
        .with_output_tokens_param(OutputTokensParam::MaxCompletionTokens)
        .complete(&request(&messages))
        .await
        .unwrap();

    let sent = server.recorded()[0].body_json();
    assert!(sent.get("max_tokens").is_none());
    assert!(sent.get("max_completion_tokens").is_none());
}

#[tokio::test]
async fn cli_uses_registry_default_output_cap() {
    let server = MockServer::start(vec![MockResponse::sse(stop_body())]).await;

    run_cli(
        &server,
        json!({"id": "test-model", "maxOutputTokens": 1234}),
        None,
    )
    .await;

    let requests = server.recorded();
    assert_eq!(requests.len(), 1);
    let sent = requests[0].body_json();
    assert_eq!(sent["max_tokens"], 1234);
    assert!(sent.get("max_completion_tokens").is_none());
}

#[tokio::test]
async fn cli_explicit_output_cap_overrides_registry_default() {
    let server = MockServer::start(vec![MockResponse::sse(stop_body())]).await;

    run_cli(
        &server,
        json!({"id": "test-model", "maxOutputTokens": 1234}),
        Some(5678),
    )
    .await;

    let requests = server.recorded();
    assert_eq!(requests.len(), 1);
    let sent = requests[0].body_json();
    assert_eq!(sent["max_tokens"], 5678);
    assert!(sent.get("max_completion_tokens").is_none());
}

#[tokio::test]
async fn cli_registry_default_uses_configured_output_tokens_param() {
    let server = MockServer::start(vec![MockResponse::sse(stop_body())]).await;

    run_cli(
        &server,
        json!({
            "id": "test-model",
            "maxOutputTokens": 2048,
            "outputTokensParam": "max_completion_tokens"
        }),
        None,
    )
    .await;

    let requests = server.recorded();
    assert_eq!(requests.len(), 1);
    let sent = requests[0].body_json();
    assert_eq!(sent["max_completion_tokens"], 2048);
    assert!(sent.get("max_tokens").is_none());
}

#[tokio::test]
async fn cli_without_output_cap_sends_neither_field() {
    let server = MockServer::start(vec![MockResponse::sse(stop_body())]).await;

    run_cli(&server, json!({"id": "test-model"}), None).await;

    let requests = server.recorded();
    assert_eq!(requests.len(), 1);
    let sent = requests[0].body_json();
    assert!(sent.get("max_tokens").is_none());
    assert!(sent.get("max_completion_tokens").is_none());
}
