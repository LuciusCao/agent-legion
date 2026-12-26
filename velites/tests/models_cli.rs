#[allow(dead_code)]
mod common;

use std::io::Cursor;
use std::path::Path;
use std::process::{Command, Output};

use common::{MockResponse, MockServer};
use serde_json::{json, Value};

const TEST_CREDENTIAL: &str = "read-media-test-credential";

fn write_registry(path: &Path, base_url: &str, model: Value) {
    let registry = json!({
        "providers": {
            "p": {
                "api": "openai-completions",
                "baseUrl": base_url,
                "apiKey": TEST_CREDENTIAL,
                "models": ["other-text-model", model],
            }
        }
    });
    std::fs::write(path, serde_json::to_vec(&registry).unwrap()).unwrap();
}

fn run_read_media(cwd: &Path, registry: &Path) -> Output {
    Command::new(env!("CARGO_BIN_EXE_velites"))
        .args([
            "--provider",
            "p",
            "--model",
            "text-only",
            "--tools",
            "read,read_media",
            "--no-sandbox",
            "inspect the image",
        ])
        .current_dir(cwd)
        .env("VELITES_MODELS_PATH", registry)
        .output()
        .unwrap()
}

fn sse_body(chunks: &[Value]) -> String {
    let mut body = chunks
        .iter()
        .map(|chunk| format!("data: {chunk}\n\n"))
        .collect::<String>();
    body.push_str("data: [DONE]\n\n");
    body
}

fn write_png(path: &Path) {
    let image = image::RgbImage::from_fn(3, 2, |x, y| {
        if (x + y) % 2 == 0 {
            image::Rgb([220, 30, 40])
        } else {
            image::Rgb([20, 60, 210])
        }
    });
    let mut encoded = Cursor::new(Vec::new());
    image::DynamicImage::ImageRgb8(image)
        .write_to(&mut encoded, image::ImageFormat::Png)
        .unwrap();
    std::fs::write(path, encoded.into_inner()).unwrap();
}

#[test]
fn models_list_json_resolves_registry_and_credentials() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("models.json");
    std::fs::write(
        &path,
        r#"{
          "providers": {
            "sqai": {
              "api": "openai-completions",
              "baseUrl": "https://example.test/v1",
              "apiKey": "$VELITES_TEST_SQAI_KEY",
              "models": ["kimi", {"id":"deepseek","maxOutputTokens":4096}]
            }
          }
        }"#,
    )
    .unwrap();
    let output = Command::new(env!("CARGO_BIN_EXE_velites"))
        .args(["models", "list", "--json"])
        .env("VELITES_MODELS_PATH", &path)
        .env("VELITES_TEST_SQAI_KEY", "test-only")
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let value: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(
        value,
        serde_json::json!([
            {"provider":"sqai","model":"deepseek"},
            {"provider":"sqai","model":"kimi"}
        ])
    );
}

#[test]
fn models_list_fails_closed_when_credential_reference_is_missing() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("models.json");
    std::fs::write(
        &path,
        r#"{"providers":{"p":{"api":"anthropic-messages","baseUrl":"https://example.test","apiKey":"$VELITES_TEST_MISSING_KEY","models":["m"]}}}"#,
    )
    .unwrap();
    let output = Command::new(env!("CARGO_BIN_EXE_velites"))
        .args(["models", "list", "--json"])
        .env("VELITES_MODELS_PATH", &path)
        .env_remove("VELITES_TEST_MISSING_KEY")
        .output()
        .unwrap();
    assert!(!output.status.success());
    assert!(String::from_utf8_lossy(&output.stderr).contains("is not set"));
}

#[test]
fn read_media_without_image_capability_remains_fail_closed_at_startup() {
    for model in [
        json!("text-only"),
        json!({"id": "text-only"}),
        json!({"id": "text-only", "input": ["text"]}),
    ] {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("models.json");
        write_registry(&path, "http://127.0.0.1:9/v1", model.clone());
        let output = run_read_media(dir.path(), &path);
        assert_eq!(output.status.code(), Some(2), "model: {model}");
        assert!(output.stdout.is_empty(), "model: {model}");
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(stderr.contains("image-input"), "{stderr}");
        assert!(stderr.contains("read_media"), "{stderr}");
        assert!(stderr.contains("capabilities"), "{stderr}");
        assert!(!stderr.contains(TEST_CREDENTIAL), "{stderr}");
    }
}

async fn assert_read_media_round_trip(model: Value) {
    let first = sse_body(&[
        json!({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "call_1", "function": {"name": "read_media", "arguments": "{\"path\":\"contact.png\"}"}}
        ]}, "finish_reason": null}]}),
        json!({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}),
    ]);
    let second = sse_body(&[json!({
        "choices": [{"delta": {"content": "done"}, "finish_reason": "stop"}]
    })]);
    let server = MockServer::start(vec![MockResponse::sse(first), MockResponse::sse(second)]).await;
    let dir = tempfile::tempdir().unwrap();
    let registry_dir = dir.path().join("registry");
    let cwd = dir.path().join("job");
    std::fs::create_dir(&registry_dir).unwrap();
    std::fs::create_dir(&cwd).unwrap();
    let registry = registry_dir.join("models.json");
    write_registry(&registry, &server.url, model);
    write_png(&cwd.join("contact.png"));

    let command_cwd = cwd.clone();
    let command_registry = registry.clone();
    let output = tokio::task::spawn_blocking(move || {
        Command::new(env!("CARGO_BIN_EXE_velites"))
            .args([
                "--provider",
                "p",
                "--model",
                "vision",
                "--tools",
                "read_media",
                "--no-sandbox",
                "--max-retries",
                "0",
                "inspect the image",
            ])
            .current_dir(command_cwd)
            .env("VELITES_MODELS_PATH", command_registry)
            .output()
            .unwrap()
    })
    .await
    .unwrap();
    assert!(
        output.status.success(),
        "stdout: {}\nstderr: {}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    assert!(String::from_utf8_lossy(&output.stdout).contains("\"type\":\"image\""));
    assert!(!String::from_utf8_lossy(&output.stderr).contains(TEST_CREDENTIAL));

    let requests = server.recorded();
    assert_eq!(requests.len(), 2);
    assert_eq!(
        requests[0].body_json()["tools"][0]["function"]["name"],
        "read_media"
    );
    let image_request = serde_json::to_string(&requests[1].body_json()).unwrap();
    assert!(image_request.contains("image_url"), "{image_request}");
    assert!(
        image_request.contains("data:image/png;base64,"),
        "{image_request}"
    );
}

#[tokio::test]
async fn read_media_accepts_input_capabilities_and_their_union_end_to_end() {
    for model in [
        json!({"id": "vision", "input": ["text", "image"]}),
        json!({"id": "vision", "capabilities": ["image-input"]}),
        json!({
            "id": "vision",
            "input": ["text"],
            "capabilities": ["image-input"]
        }),
    ] {
        assert_read_media_round_trip(model).await;
    }
}

#[test]
fn duplicate_model_fields_fail_with_id_field_and_no_credentials() {
    let cases = [
        (
            "duplicate-input-model",
            "input",
            r#""id":"duplicate-input-model","input":["text"],"input":["text","image"]"#,
        ),
        (
            "duplicate-id-model",
            "id",
            r#""id":"duplicate-id-model","id":"duplicate-id-model-2","input":["text"]"#,
        ),
        (
            "duplicate-capabilities-model",
            "capabilities",
            r#""id":"duplicate-capabilities-model","capabilities":[],"capabilities":["image-input"],"input":["text"]"#,
        ),
        (
            "duplicate-output-cap-model",
            "maxOutputTokens",
            r#""id":"duplicate-output-cap-model","maxOutputTokens":1024,"maxOutputTokens":2048,"input":["text"]"#,
        ),
        (
            "duplicate-thinking-model",
            "thinkingBudgets",
            r#""id":"duplicate-thinking-model","thinkingBudgets":{},"thinkingBudgets":{"high":1024},"input":["text"]"#,
        ),
        (
            "duplicate-output-param-model",
            "outputTokensParam",
            r#""id":"duplicate-output-param-model","outputTokensParam":"max_tokens","outputTokensParam":"max_completion_tokens","input":["text"]"#,
        ),
    ];
    for (model_id, field, fields) in cases {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("models.json");
        let raw = format!(
            r#"{{"providers":{{"p":{{"api":"openai-completions","baseUrl":"https://example.test/v1","apiKey":"{TEST_CREDENTIAL}","models":[{{{fields}}}]}}}}}}"#
        );
        std::fs::write(&path, raw).unwrap();
        let output = Command::new(env!("CARGO_BIN_EXE_velites"))
            .args(["models", "list", "--json"])
            .current_dir(dir.path())
            .env("VELITES_MODELS_PATH", &path)
            .output()
            .unwrap();
        assert_eq!(output.status.code(), Some(2), "field: {field}");
        assert!(output.stdout.is_empty(), "field: {field}");
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(stderr.contains("duplicate field"), "{stderr}");
        assert!(stderr.contains(model_id), "{stderr}");
        assert!(stderr.contains(field), "{stderr}");
        assert!(!stderr.contains(TEST_CREDENTIAL), "{stderr}");
    }
}

#[test]
fn gateway_without_registry_ignores_legacy_env_bridge() {
    // #1102: the config.json / VELITES_BASE_URL bridge is removed. Even with
    // both legacy variables set, a direct gateway/openai_compat run without a
    // registry is a harness error (exit 2) pointing at models.json — never a
    // request against the env-supplied endpoint.
    let dir = tempfile::tempdir().unwrap();
    let missing = dir.path().join("missing-models.json");
    for provider in ["gateway", "openai_compat"] {
        let output = Command::new(env!("CARGO_BIN_EXE_velites"))
            .args([
                "--provider",
                provider,
                "--model",
                "m",
                "--no-sandbox",
                "say done",
            ])
            .current_dir(dir.path())
            .env("VELITES_MODELS_PATH", &missing)
            .env("VELITES_BASE_URL", "http://127.0.0.1:9/v1")
            .env("VELITES_API_KEY", "test-only")
            .output()
            .unwrap();
        assert_eq!(output.status.code(), Some(2), "provider {provider}");
        assert!(output.stdout.is_empty(), "provider {provider}");
        // The error names the registry path, the provider, the migration
        // doc, and the removed bridge so operators know where to move.
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(stderr.contains("missing-models.json"), "{stderr}");
        assert!(stderr.contains(&format!("{provider:?}")), "{stderr}");
        assert!(stderr.contains("velites-model-registry.md"), "{stderr}");
        assert!(stderr.contains("config.json"), "{stderr}");
        assert!(stderr.contains("VELITES_BASE_URL"), "{stderr}");
    }
}
