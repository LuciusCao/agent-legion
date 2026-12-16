//! In-stream error classification for the OpenAI-compatible provider.
//! All attempts run through RetryProvider against tests/common::MockServer.

#[allow(dead_code)]
mod common;

use std::time::Duration;

use common::{MockResponse, MockServer};
use serde_json::{json, Value};
use velites::events::ContentBlock;
use velites::provider::openai_compat::OpenAiCompatProvider;
use velites::provider::retry::RetryProvider;
use velites::provider::{CompletionRequest, Provider};

fn provider(server: &MockServer) -> OpenAiCompatProvider {
    OpenAiCompatProvider::new("gateway".into(), server.url.clone(), "sk-test".into()).unwrap()
}

fn retrying(server: &MockServer, max_retries: u32) -> RetryProvider<OpenAiCompatProvider> {
    RetryProvider::new(provider(server), max_retries, Duration::from_millis(1))
}

fn request() -> CompletionRequest<'static> {
    CompletionRequest {
        model: "kimi-k2.6",
        system: "",
        messages: &[],
        tools: &[],
        thinking: None,
    }
}

fn sse_body(chunks: &[Value]) -> String {
    let mut body = String::new();
    for chunk in chunks {
        body.push_str("data: ");
        body.push_str(&chunk.to_string());
        body.push_str("\n\n");
    }
    body.push_str("data: [DONE]\n\n");
    body
}

fn successful_sse(text: &str) -> String {
    sse_body(&[
        json!({"choices": [{"delta": {"content": text}, "finish_reason": "stop"}]}),
        json!({"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}),
    ])
}

fn stream_error_sse(error: Value) -> String {
    sse_body(&[
        json!({"choices": [{"delta": {"content": "partial-must-not-leak"}}]}),
        json!({"error": error}),
    ])
}

async fn assert_fail_fast(response: MockResponse, expected_detail: &str) {
    let server = MockServer::start(vec![response]).await;
    let err = retrying(&server, 3).complete(&request()).await.unwrap_err();
    assert!(!err.is_retryable(), "must be deterministic: {err}");
    assert!(
        err.to_string().contains(expected_detail),
        "expected {expected_detail:?} in {err}"
    );
    assert_eq!(server.recorded().len(), 1, "deterministic error retried");
}

#[tokio::test]
async fn generic_error_after_partial_sse_retries_and_returns_only_successful_content() {
    let server = MockServer::start(vec![
        MockResponse::sse(stream_error_sse(json!({
            "message": "upstream unavailable"
        }))),
        MockResponse::sse(successful_sse("recovered")),
    ])
    .await;

    let message = retrying(&server, 3)
        .complete(&request())
        .await
        .expect("generic in-stream error should be retried");

    assert_eq!(
        message.content,
        vec![ContentBlock::Text {
            text: "recovered".into()
        }]
    );
    assert_eq!(
        server.recorded().len(),
        2,
        "failed attempt plus exactly one recovery attempt"
    );
}

#[tokio::test]
async fn persistent_generic_stream_errors_stop_at_max_retries() {
    let server = MockServer::start(vec![
        MockResponse::sse(stream_error_sse(json!({
            "message": "upstream unavailable"
        })));
        3
    ])
    .await;

    let err = retrying(&server, 2).complete(&request()).await.unwrap_err();

    assert!(err.is_retryable(), "last generic error is transient: {err}");
    assert!(err.to_string().contains("upstream unavailable"));
    assert_eq!(
        server.recorded().len(),
        3,
        "initial attempt plus max_retries=2"
    );
}

#[tokio::test]
async fn unknown_error_code_and_type_default_to_transient() {
    let server = MockServer::start(vec![
        MockResponse::sse(stream_error_sse(json!({
            "message": "mystery upstream failure",
            "code": "upstream_failure",
            "type": "api_error"
        }))),
        MockResponse::sse(successful_sse("recovered")),
    ])
    .await;

    let message = retrying(&server, 1)
        .complete(&request())
        .await
        .expect("unknown OpenAI error metadata must not suppress retry");

    assert_eq!(
        message.content,
        vec![ContentBlock::Text {
            text: "recovered".into()
        }]
    );
    assert_eq!(server.recorded().len(), 2);
}

#[tokio::test]
async fn deterministic_error_codes_and_types_fail_fast() {
    let errors = [
        json!({"message": "generic detail", "code": "invalid_api_key"}),
        json!({"message": "generic detail", "type": "authentication_error"}),
        json!({"message": "generic detail", "code": "permission_denied"}),
        json!({"message": "generic detail", "code": "insufficient_permissions"}),
        json!({"message": "generic detail", "code": 401}),
        json!({"message": "generic detail", "code": "invalid_request"}),
        json!({"message": "generic detail", "type": "invalid_request_error"}),
        json!({"message": "generic detail", "code": "model_not_found"}),
        json!({"message": "generic detail", "code": "unknown_model"}),
        json!({"message": "generic detail", "code": "context_length_exceeded"}),
        json!({"message": "generic detail", "code": "context_window_exceeded"}),
    ];

    for error in errors {
        assert_fail_fast(
            MockResponse::sse(stream_error_sse(error)),
            "stream error: generic detail",
        )
        .await;
    }
}

#[tokio::test]
async fn explicit_deterministic_error_text_fails_fast() {
    let messages = [
        "Incorrect API key provided",
        "Authentication failed for this request",
        "Unauthorized",
        "Permission denied",
        "Invalid request: messages are malformed",
        "Bad request",
        "Model no-such-model not found",
        "Model no-such-model does not exist",
        "Unknown model: no-such-model",
        "This model's maximum context length is exceeded",
        "The context window is too small for this request",
    ];

    for message in messages {
        assert_fail_fast(
            MockResponse::sse(stream_error_sse(json!({"message": message}))),
            message,
        )
        .await;
    }
}

#[tokio::test]
async fn http_200_non_streaming_openai_error_body_stays_fail_fast() {
    assert_fail_fast(
        MockResponse::json(
            200,
            r#"{"error":{"message":"upstream unavailable","type":"api_error"}}"#,
        ),
        "HTTP 200 error body: upstream unavailable",
    )
    .await;
}

#[tokio::test]
async fn http_200_non_streaming_gateway_code_msg_stays_fail_fast() {
    assert_fail_fast(
        MockResponse::json(200, r#"{"code":1,"msg":"model error.","data":{}}"#),
        "HTTP 200 error body: code=1: model error.",
    )
    .await;
}

#[tokio::test]
async fn sse_gateway_code_msg_stays_fail_fast() {
    assert_fail_fast(
        MockResponse::sse(sse_body(&[json!({
            "code": 1,
            "msg": "model error.",
            "data": {}
        })])),
        "stream error: code=1: model error.",
    )
    .await;
}
