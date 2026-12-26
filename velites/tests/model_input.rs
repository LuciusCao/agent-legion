use std::collections::BTreeSet;

use serde_json::{json, Value};
use velites::models::{
    list_available, load, resolve, ApiKind, ListedModel, ModelCapability, ModelEntry, ModelsFile,
};

const SECRET: &str = "credential-must-not-leak";

fn registry_json(models: Value) -> Value {
    json!({
        "providers": {
            "p": {
                "api": "openai-completions",
                "baseUrl": "https://example.test/v1",
                "apiKey": SECRET,
                "models": models,
            }
        }
    })
}

fn load_registry_raw(raw: &str) -> anyhow::Result<ModelsFile> {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("models.json");
    std::fs::write(&path, raw).unwrap();
    load(&path)
}

fn registry(models: Value) -> ModelsFile {
    load_registry_raw(&serde_json::to_string(&registry_json(models)).unwrap()).unwrap()
}

fn load_error(model: Value) -> String {
    let raw = serde_json::to_string(&registry_json(json!([model]))).unwrap();
    format!("{:#}", load_registry_raw(&raw).unwrap_err())
}

fn sample() -> ModelsFile {
    load_registry_raw(
        r#"{
          "providers": {
            "anthropic": {
              "api": "anthropic-messages",
              "baseUrl": "https://api.anthropic.com",
              "apiKey": "literal-test-key",
              "models": [
                "claude-haiku",
                {"id":"claude-sonnet","maxOutputTokens":8192,"thinkingBudgets":{"high":4096},"capabilities":["image-input"]}
              ]
            }
          }
        }"#,
    )
    .unwrap()
}

#[test]
fn lists_and_resolves_models() {
    let file = sample();
    assert_eq!(
        list_available(&file).unwrap(),
        vec![
            ListedModel {
                provider: "anthropic".into(),
                model: "claude-haiku".into(),
            },
            ListedModel {
                provider: "anthropic".into(),
                model: "claude-sonnet".into(),
            },
        ]
    );
    let resolved = resolve(&file, "anthropic", "claude-sonnet").unwrap();
    assert_eq!(resolved.api, ApiKind::AnthropicMessages);
    assert_eq!(resolved.model.max_output_tokens, Some(8192));
    assert!(resolved.model.supports_image_input());
    assert!(!resolve(&file, "anthropic", "claude-haiku")
        .unwrap()
        .model
        .supports_image_input());
}

#[test]
fn rejects_unknown_model_before_network_call() {
    let error = resolve(&sample(), "anthropic", "missing").unwrap_err();
    assert!(error.to_string().contains("is not configured"));
}

#[test]
fn legacy_capabilities_and_text_defaults_survive_mixed_model_entries() {
    let file = registry(json!([
        "gpt-4o-vision-looking-name",
        {"id": "legacy-image", "capabilities": ["image-input"]},
        {"id": "default-object"},
        {"id": "explicit-text", "input": ["text"]},
    ]));

    assert_eq!(list_available(&file).unwrap().len(), 4);
    assert!(resolve(&file, "p", "legacy-image")
        .unwrap()
        .model
        .supports_image_input());
    for id in [
        "gpt-4o-vision-looking-name",
        "default-object",
        "explicit-text",
    ] {
        let model = resolve(&file, "p", id).unwrap().model;
        assert!(model.capabilities.is_empty(), "{id}");
        assert!(!model.supports_image_input(), "{id}");
    }
}

#[test]
fn input_image_is_normalized_into_resolved_capabilities() {
    let file = registry(json!([
        {"id": "vision", "input": ["text", "image"]},
    ]));
    let ModelEntry::Config(declared) = &file.providers["p"].models[0] else {
        unreachable!()
    };
    assert!(declared.supports_image_input());
    let model = resolve(&file, "p", "vision").unwrap().model;
    assert_eq!(
        model.capabilities,
        BTreeSet::from([ModelCapability::ImageInput])
    );
    assert!(model.supports_image_input());
}

#[test]
fn input_and_capabilities_are_a_union_without_downgrade() {
    let file = registry(json!([
        {
            "id": "combined",
            "input": ["text"],
            "capabilities": ["image-input"]
        },
        {
            "id": "both-image-declarations",
            "input": ["text", "image"],
            "capabilities": ["image-input"]
        },
    ]));
    for id in ["combined", "both-image-declarations"] {
        let model = resolve(&file, "p", id).unwrap().model;
        assert_eq!(
            model.capabilities,
            BTreeSet::from([ModelCapability::ImageInput]),
            "{id}"
        );
    }
}

#[test]
fn invalid_input_declarations_fail_with_model_field_and_no_credentials() {
    let cases = [
        (json!([]), "must not be empty"),
        (json!(["image"]), "must contain `text`"),
        (json!(["text", "audio"]), "unknown variant"),
        (json!(["text", "video"]), "unknown variant"),
        (json!(["text", "text"]), "duplicate modality"),
        (json!(["text", "image", "image"]), "duplicate modality"),
        (json!("text"), "invalid type"),
        (json!(["text", 7]), "invalid type"),
        (json!(["text", true]), "invalid type"),
        (json!({"text": true}), "invalid type"),
        (json!(null), "invalid type"),
    ];
    for (input, expected) in cases {
        let error = load_error(json!({"id": "broken-model", "input": input}));
        assert!(error.contains("broken-model"), "{error}");
        assert!(error.contains("input"), "{error}");
        assert!(error.contains(expected), "{error}");
        assert!(!error.contains(SECRET), "{error}");
    }
}

#[test]
fn unknown_model_fields_fail_with_model_field_and_no_credentials() {
    for field in ["modalities", "unexpected"] {
        let mut model = json!({"id": "unknown-field-model", "input": ["text"]});
        model[field] = json!(["text", "image"]);
        let error = load_error(model);
        assert!(error.contains("unknown-field-model"), "{error}");
        assert!(error.contains("unknown field"), "{error}");
        assert!(error.contains(field), "{error}");
        assert!(!error.contains(SECRET), "{error}");
    }
}

#[test]
fn duplicate_model_object_fields_remain_rejected() {
    let raw = r#"{
      "providers": {"p": {
        "api": "openai-completions",
        "baseUrl": "https://example.test/v1",
        "apiKey": "credential-must-not-leak",
        "models": [{"id": "first", "id": "second", "input": ["text"]}]
      }}
    }"#;
    let error = format!("{:#}", load_registry_raw(raw).unwrap_err());
    assert!(error.contains("invalid JSON"), "{error}");
    assert!(error.contains("first"), "{error}");
    assert!(error.contains("duplicate field"), "{error}");
    assert!(error.contains("id"), "{error}");
    assert!(!error.contains(SECRET), "{error}");
}

#[test]
fn malformed_json_fails_at_load_without_exposing_credentials() {
    let raw = r#"{
      "providers": {"p": {
        "api": "openai-completions",
        "baseUrl": "https://example.test/v1",
        "apiKey": "credential-must-not-leak",
        "models": [{"id": "broken-model", "input": ["text",]}]
      }}
    }"#;
    let error = format!("{:#}", load_registry_raw(raw).unwrap_err());
    assert!(error.contains("invalid JSON"), "{error}");
    assert!(error.contains("models.json"), "{error}");
    assert!(!error.contains(SECRET), "{error}");
}
