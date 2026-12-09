//! Multimodal request-wire contracts. No real model calls: every provider is
//! backed by the local scripted HTTP server.

#[allow(dead_code)]
mod common;

use std::collections::BTreeMap;

use base64::Engine;
use common::{MockResponse, MockServer};
use serde_json::json;
use velites::events::{ContentBlock, Message, Role};
use velites::provider::anthropic::AnthropicProvider;
use velites::provider::openai_compat::OpenAiCompatProvider;
use velites::provider::{CompletionRequest, Provider, ToolSpec};

fn openai_stop() -> MockResponse {
    MockResponse::sse(
        "data: {\"choices\":[{\"delta\":{},\"finish_reason\":\"stop\"}]}\n\ndata: [DONE]\n\n",
    )
}

fn anthropic_stop() -> MockResponse {
    MockResponse::sse(
        "data: {\"type\":\"message_start\",\"message\":{\"usage\":{\"input_tokens\":1}}}\n\n\
         data: {\"type\":\"message_delta\",\"delta\":{\"stop_reason\":\"end_turn\"},\"usage\":{\"output_tokens\":1}}\n\n\
         data: {\"type\":\"message_stop\"}\n\n",
    )
}

fn image_result(id: &str, path: &str, payload: &[u8]) -> Message {
    Message::tool_result(
        id.into(),
        "read_media".into(),
        vec![
            ContentBlock::Text {
                text: format!("metadata for {path}"),
            },
            ContentBlock::image("image/png".into(), path.into(), payload.to_vec()),
        ],
        false,
    )
}

fn assistant_with_calls(calls: &[&str]) -> Message {
    Message::bare(
        Role::Assistant,
        calls
            .iter()
            .map(|id| ContentBlock::ToolCall {
                id: (*id).into(),
                name: "read_media".into(),
                arguments: json!({"path": format!("{id}.png")}),
            })
            .collect(),
    )
}

fn history_with_multiple_rounds() -> Vec<Message> {
    let mut second_assistant = assistant_with_calls(&["c3"]);
    second_assistant.content.insert(
        0,
        ContentBlock::Text {
            text: "next".into(),
        },
    );
    vec![
        Message::user("inspect all contact sheets".into()),
        assistant_with_calls(&["c1", "c2"]),
        image_result("c1", "first.png", b"first-image"),
        image_result("c2", "second.png", b"second-image"),
        second_assistant,
        image_result("c3", "third.png", b"third-image"),
    ]
}

fn request<'a>(messages: &'a [Message], tools: &'a [ToolSpec]) -> CompletionRequest<'a> {
    CompletionRequest {
        model: "vision-model",
        system: "",
        messages,
        tools,
        thinking: None,
    }
}

fn openai(server: &MockServer) -> OpenAiCompatProvider {
    OpenAiCompatProvider::new("openai".into(), server.url.clone(), "key".into())
        .unwrap()
        .with_image_input(true)
}

fn anthropic(server: &MockServer) -> AnthropicProvider {
    AnthropicProvider::new(
        "anthropic".into(),
        server.url.clone(),
        "key".into(),
        "2023-06-01".into(),
        Some(1024),
        BTreeMap::new(),
    )
    .unwrap()
    .with_image_input(true)
}

fn expected_uri(payload: &[u8]) -> String {
    format!(
        "data:image/png;base64,{}",
        base64::engine::general_purpose::STANDARD.encode(payload)
    )
}

#[tokio::test]
async fn openai_groups_text_tool_results_then_ordered_synthetic_image_users() {
    let server = MockServer::start(vec![openai_stop()]).await;
    let messages = history_with_multiple_rounds();
    openai(&server)
        .complete(&request(&messages, &[]))
        .await
        .unwrap();

    let body = server.recorded()[0].body_json();
    let wire = body["messages"].as_array().unwrap();
    assert_eq!(wire.len(), 8);
    assert_eq!(wire[2]["role"], "tool");
    assert_eq!(wire[2]["content"], "metadata for first.png");
    assert_eq!(wire[3]["role"], "tool");
    assert_eq!(wire[3]["content"], "metadata for second.png");
    assert_eq!(wire[4]["role"], "user");
    let first_group = wire[4]["content"].as_array().unwrap();
    assert_eq!(first_group.len(), 4);
    assert!(first_group[0]["text"].as_str().unwrap().contains("c1"));
    assert_eq!(first_group[1]["type"], "image_url");
    assert_eq!(
        first_group[1]["image_url"]["url"],
        expected_uri(b"first-image")
    );
    assert!(first_group[2]["text"].as_str().unwrap().contains("c2"));
    assert_eq!(
        first_group[3]["image_url"]["url"],
        expected_uri(b"second-image")
    );
    assert_eq!(wire[5]["role"], "assistant");
    assert_eq!(wire[6]["role"], "tool");
    assert_eq!(wire[6]["tool_call_id"], "c3");
    assert_eq!(
        wire[7]["content"][1]["image_url"]["url"],
        expected_uri(b"third-image")
    );
    // Images are not smuggled into the ordinary textual tool result.
    assert!(!wire[2]["content"].as_str().unwrap().contains("base64"));
    assert!(!wire[3]["content"].as_str().unwrap().contains("base64"));
}

#[tokio::test]
async fn anthropic_embeds_each_image_inside_its_own_tool_result() {
    let server = MockServer::start(vec![anthropic_stop()]).await;
    let messages = history_with_multiple_rounds();
    anthropic(&server)
        .complete(&request(&messages, &[]))
        .await
        .unwrap();

    let body = server.recorded()[0].body_json();
    let wire = body["messages"].as_array().unwrap();
    assert_eq!(wire.len(), 5);
    let first_group = wire[2]["content"].as_array().unwrap();
    assert_eq!(first_group.len(), 2);
    for (index, (id, path, payload)) in [
        ("c1", "first.png", b"first-image".as_slice()),
        ("c2", "second.png", b"second-image".as_slice()),
    ]
    .into_iter()
    .enumerate()
    {
        let result = &first_group[index];
        assert_eq!(result["type"], "tool_result");
        assert_eq!(result["tool_use_id"], id);
        assert_eq!(result["content"][0]["type"], "text");
        assert!(result["content"][0]["text"]
            .as_str()
            .unwrap()
            .contains(path));
        assert_eq!(result["content"][1]["type"], "image");
        assert_eq!(result["content"][1]["source"]["type"], "base64");
        assert_eq!(result["content"][1]["source"]["media_type"], "image/png");
        assert_eq!(
            result["content"][1]["source"]["data"],
            base64::engine::general_purpose::STANDARD.encode(payload)
        );
    }
    let second_group = wire[4]["content"].as_array().unwrap();
    assert_eq!(second_group.len(), 1);
    assert_eq!(second_group[0]["tool_use_id"], "c3");
    assert_eq!(
        second_group[0]["content"][1]["source"]["data"],
        base64::engine::general_purpose::STANDARD.encode(b"third-image")
    );
}

#[tokio::test]
async fn text_only_anthropic_tool_result_keeps_legacy_string_shape() {
    let server = MockServer::start(vec![anthropic_stop()]).await;
    let messages = vec![Message::tool_result(
        "c1".into(),
        "read".into(),
        vec![ContentBlock::Text {
            text: "plain".into(),
        }],
        false,
    )];
    anthropic(&server)
        .complete(&request(&messages, &[]))
        .await
        .unwrap();
    let body = server.recorded()[0].body_json();
    assert_eq!(body["messages"][0]["content"][0]["content"], "plain");
}

#[tokio::test]
async fn non_visual_model_fails_before_any_http_request_for_both_providers() {
    let tools = vec![ToolSpec {
        name: "read_media".into(),
        description: "read an image".into(),
        parameters: json!({"type": "object"}),
    }];
    let messages = vec![Message::user("inspect".into())];

    let openai_server = MockServer::start(Vec::new()).await;
    let openai =
        OpenAiCompatProvider::new("openai".into(), openai_server.url.clone(), "key".into())
            .unwrap();
    let error = openai
        .complete(&request(&messages, &tools))
        .await
        .unwrap_err();
    assert!(error.to_string().contains("image-input"), "{error}");
    assert!(openai_server.recorded().is_empty());

    let anthropic_server = MockServer::start(Vec::new()).await;
    let anthropic = AnthropicProvider::new(
        "anthropic".into(),
        anthropic_server.url.clone(),
        "key".into(),
        "2023-06-01".into(),
        None,
        BTreeMap::new(),
    )
    .unwrap();
    let error = anthropic
        .complete(&request(&messages, &tools))
        .await
        .unwrap_err();
    assert!(error.to_string().contains("image-input"), "{error}");
    assert!(anthropic_server.recorded().is_empty());
}

#[tokio::test]
async fn metadata_deserialized_without_private_bytes_cannot_be_silently_dropped() {
    let server = MockServer::start(Vec::new()).await;
    let original = image_result("c1", "first.png", b"first-image");
    let public = serde_json::to_string(&original).unwrap();
    assert!(!public.contains("base64"));
    let decoded: Message = serde_json::from_str(&public).unwrap();
    let error = openai(&server)
        .complete(&request(&[decoded], &[]))
        .await
        .unwrap_err();
    assert!(
        error.to_string().contains("no process-private bytes"),
        "{error}"
    );
    assert!(server.recorded().is_empty());
}

#[tokio::test]
async fn misplaced_user_image_is_rejected_instead_of_dropped() {
    let server = MockServer::start(Vec::new()).await;
    let message = Message::bare(
        Role::User,
        vec![ContentBlock::image(
            "image/png".into(),
            "first.png".into(),
            b"first-image".to_vec(),
        )],
    );
    let error = openai(&server)
        .complete(&request(&[message], &[]))
        .await
        .unwrap_err();
    assert!(error
        .to_string()
        .contains("only in read_media tool results"));
    assert!(server.recorded().is_empty());
}

#[tokio::test]
async fn multimodal_request_body_cap_fails_before_http() {
    let server = MockServer::start(Vec::new()).await;
    let messages = vec![
        Message::user("x".repeat(32 * 1024 * 1024)),
        image_result("c1", "first.png", b"first-image"),
    ];
    let error = openai(&server)
        .complete(&request(&messages, &[]))
        .await
        .unwrap_err();
    assert!(error.to_string().contains("request body"), "{error}");
    assert!(error.to_string().contains("33554432"), "{error}");
    assert!(server.recorded().is_empty());
}
