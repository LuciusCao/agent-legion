//! Directed single-file JSON patch contract (#1684), through public tool dispatch.

use serde_json::{json, Value};
use velites::tools::{ToolContext, ToolKind, ToolOutput};

fn ctx(cwd: &std::path::Path) -> ToolContext {
    ToolContext {
        cwd: cwd.canonicalize().unwrap(),
        cancel: velites::cancel::CancelToken::default(),
        sandbox: None,
        read_roots: Vec::new(),
        skill_dirs: Vec::new(),
    }
}

fn text(output: &ToolOutput) -> String {
    match &output.content[0] {
        velites::events::ContentBlock::Text { text } => text.clone(),
        other => panic!("expected text content, got {other:?}"),
    }
}

async fn patch(cwd: &std::path::Path, operations: Value) -> ToolOutput {
    ToolKind::Json
        .execute(
            &json!({"op": "patch", "path": "spec.json", "operations": operations}),
            &ctx(cwd),
        )
        .await
}

async fn patch_with_keys(
    cwd: &std::path::Path,
    operations: Value,
    allowed_keys: Option<Value>,
) -> ToolOutput {
    let mut args = json!({"op": "patch", "path": "spec.json", "operations": operations});
    if let Some(keys) = allowed_keys {
        args["allowed_keys"] = keys;
    }
    ToolKind::Json.execute(&args, &ctx(cwd)).await
}

fn raw(cwd: &std::path::Path) -> Vec<u8> {
    std::fs::read(cwd.join("spec.json")).unwrap()
}

fn parsed(cwd: &std::path::Path) -> Value {
    serde_json::from_slice(&raw(cwd)).unwrap()
}

fn assert_no_tmp(cwd: &std::path::Path) {
    let leftovers: Vec<_> = std::fs::read_dir(cwd)
        .unwrap()
        .map(|entry| entry.unwrap().file_name())
        .filter(|name| name.to_string_lossy().contains(".velites-tmp-"))
        .collect();
    assert!(
        leftovers.is_empty(),
        "temporary files left behind: {leftovers:?}"
    );
}

#[tokio::test]
async fn merge_by_id_preserves_mechanical_and_adjacent_fields() {
    let dir = tempfile::tempdir().unwrap();
    let original = br#"{
  "entries": [
    {"id": "k1", "source_function": "keep-me", "ordinal": 7, "content": {"old": true}},
    {"id": "k2", "source_function": "neighbor", "content": "untouched"}
  ],
  "hash": "mechanical-root"
}"#;
    std::fs::write(dir.path().join("spec.json"), original).unwrap();

    let output = patch(
        dir.path(),
        json!([{
            "op": "merge", "query": "entries",
            "selector": {"key": "id", "equals": "k1"},
            "value": {"content": {"new": [1, null]}, "reviewed": true}
        }]),
    )
    .await;
    assert!(!output.is_error, "{}", text(&output));
    let updated = parsed(dir.path());
    assert_eq!(updated["entries"][0]["source_function"], "keep-me");
    assert_eq!(updated["entries"][0]["ordinal"], 7);
    assert_eq!(updated["entries"][0]["content"], json!({"new": [1, null]}));
    assert_eq!(updated["entries"][0]["reviewed"], true);
    assert_eq!(
        updated["entries"][1],
        json!({
            "id": "k2", "source_function": "neighbor", "content": "untouched"
        })
    );
    assert_eq!(updated["hash"], "mechanical-root");
    assert!(!raw(dir.path()).contains(&b'\n'), "patch must stay compact");
    assert_no_tmp(dir.path());
}

#[tokio::test]
async fn ordered_operations_see_prior_successes_on_root_and_nested_arrays() {
    let dir = tempfile::tempdir().unwrap();
    std::fs::write(
        dir.path().join("spec.json"),
        json!({
            "groups": [{"entries": [{"id": "nested", "step": 0, "keep": true}]}],
            "root_keep": 1
        })
        .to_string(),
    )
    .unwrap();
    let output = patch(
        dir.path(),
        json!([
            {"op": "merge", "query": "groups[0].entries", "selector": {"key": "id", "equals": "nested"}, "value": {"id": "renamed", "step": 1}},
            {"op": "merge", "query": "groups[0].entries", "selector": {"key": "id", "equals": "renamed"}, "value": {"step": 2, "seen": true}},
            {"op": "merge", "query": "$", "value": {"root_added": [1, 2]}}
        ]),
    )
    .await;
    assert!(!output.is_error, "{}", text(&output));
    let updated = parsed(dir.path());
    assert_eq!(updated["groups"][0]["entries"][0]["step"], 2);
    assert_eq!(updated["groups"][0]["entries"][0]["seen"], true);
    assert_eq!(updated["groups"][0]["entries"][0]["keep"], true);
    assert_eq!(updated["root_keep"], 1);
    assert_eq!(updated["root_added"], json!([1, 2]));

    std::fs::write(
        dir.path().join("spec.json"),
        json!([{"id": "root", "value": 0, "mechanical": "kept"}]).to_string(),
    )
    .unwrap();
    let output = patch(
        dir.path(),
        json!([
            {"op": "merge", "query": "$", "selector": {"key": "id", "equals": "root"}, "value": {"value": 1}},
            {"op": "merge", "query": "$", "selector": {"key": "id", "equals": "root"}, "value": {"value": 2}}
        ]),
    )
    .await;
    assert!(!output.is_error, "{}", text(&output));
    assert_eq!(
        parsed(dir.path())[0],
        json!({"id": "root", "value": 2, "mechanical": "kept"})
    );
}

#[tokio::test]
async fn merge_is_shallow_and_null_is_an_ordinary_value() {
    let dir = tempfile::tempdir().unwrap();
    std::fs::write(
        dir.path().join("spec.json"),
        json!({"nested": {"old": true, "untouched": 1}, "nullable": "old", "array": [1]})
            .to_string(),
    )
    .unwrap();
    let output = patch(
        dir.path(),
        json!([{
            "op": "merge", "query": "$",
            "value": {"nested": {"replacement": true}, "nullable": null, "array": [{"x": 1}]}
        }]),
    )
    .await;
    assert!(!output.is_error, "{}", text(&output));
    let updated = parsed(dir.path());
    assert_eq!(updated["nested"], json!({"replacement": true}));
    assert!(updated.as_object().unwrap().contains_key("nullable"));
    assert_eq!(updated["nullable"], Value::Null);
    assert_eq!(updated["array"], json!([{"x": 1}]));
}

#[tokio::test]
async fn selector_zero_and_multiple_matches_fail_without_echoing_secrets() {
    let dir = tempfile::tempdir().unwrap();
    let original = br#"{"entries":[{"id":"duplicate","keep":1},{"id":"duplicate","keep":2}],"canary":"file-canary"}"#;
    std::fs::write(dir.path().join("spec.json"), original).unwrap();
    let output = patch(
        dir.path(),
        json!([
            {"op": "merge", "query": "entries", "selector": {"key": "id", "equals": "expected-secret-id"}, "value": {"secret-value": "do-not-echo"}},
            {"op": "merge", "query": "entries", "selector": {"key": "id", "equals": "duplicate"}, "value": {"keep": 9}}
        ]),
    )
    .await;
    assert!(output.is_error);
    let message = text(&output);
    assert!(message.contains("operation 0"), "{message}");
    assert!(message.contains("matches=0"), "{message}");
    assert!(message.contains("array_len=2"), "{message}");
    assert!(message.contains("operation 1"), "{message}");
    assert!(message.contains("matches=2"), "{message}");
    for forbidden in [
        "expected-secret-id",
        "do-not-echo",
        "secret-value",
        "duplicate",
    ] {
        assert!(
            !message.contains(forbidden),
            "error leaked {forbidden}: {message}"
        );
    }
    assert_eq!(raw(dir.path()), original);
    assert_no_tmp(dir.path());
}

#[tokio::test]
async fn selector_uses_decoded_exact_unicode_without_coercion_or_normalization() {
    let dir = tempfile::tempdir().unwrap();
    let original = json!({"entries": [
        {"id": "dot.\"中文", "hit": false},
        {"id": "é", "nfc": true},
        {"id": "e\u{301}", "nfd": true},
        {"id": "Case", "case": true},
        {"id": " padded ", "padded": true},
        {"id": 1, "numeric": true},
        {"id": "1", "string": true},
        {"meta": {"id": "nested-only"}, "direct": false},
        {"id": ["dot.\"中文"], "non_string": true}
    ]})
    .to_string();
    std::fs::write(dir.path().join("spec.json"), &original).unwrap();

    let output = patch(
        dir.path(),
        json!([{"op": "merge", "query": "entries", "selector": {"key": "id", "equals": "dot.\"中文"}, "value": {"hit": true}}]),
    )
    .await;
    assert!(!output.is_error, "{}", text(&output));
    assert_eq!(parsed(dir.path())["entries"][0]["hit"], true);

    for equals in ["case", "Case ", "padded"] {
        let before = raw(dir.path());
        let output = patch(
            dir.path(),
            json!([{"op": "merge", "query": "entries", "selector": {"key": "id", "equals": equals}, "value": {"hit": true}}]),
        )
        .await;
        assert!(
            output.is_error,
            "selector unexpectedly coerced/normalized {equals:?}"
        );
        assert!(text(&output).contains("matches=0"));
        assert_eq!(raw(dir.path()), before);
    }

    for (equals, index) in [("é", 1), ("e\u{301}", 2)] {
        let before = parsed(dir.path());
        let output = patch(
            dir.path(),
            json!([{"op": "merge", "query": "entries", "selector": {"key": "id", "equals": equals}, "value": {"matched": true}}]),
        )
        .await;
        assert!(!output.is_error, "{}", text(&output));
        let updated = parsed(dir.path());
        assert_eq!(updated["entries"][index]["matched"], true);
        let other = if index == 1 { 2 } else { 1 };
        assert_eq!(updated["entries"][other], before["entries"][other]);
    }

    let before = raw(dir.path());
    let output = patch(
        dir.path(),
        json!([{"op": "merge", "query": "entries", "selector": {"key": "id", "equals": "1"}, "value": {"string": false, "matched": true}}]),
    )
    .await;
    assert!(!output.is_error, "{}", text(&output));
    let updated = parsed(dir.path());
    assert_eq!(updated["entries"][5]["numeric"], true);
    assert!(updated["entries"][5].get("matched").is_none());
    assert_eq!(updated["entries"][6]["matched"], true);
    assert_ne!(raw(dir.path()), before);

    let before = raw(dir.path());
    let output = patch(
        dir.path(),
        json!([{"op": "merge", "query": "entries", "selector": {"key": "id", "equals": "nested-only"}, "value": {"direct": true}}]),
    )
    .await;
    assert!(output.is_error);
    assert!(text(&output).contains("matches=0"));
    assert_eq!(raw(dir.path()), before);
}

#[tokio::test]
async fn set_supports_selector_and_lenient_container_values() {
    let dir = tempfile::tempdir().unwrap();
    std::fs::write(
        dir.path().join("spec.json"),
        json!({"entries": [{"id": "a", "content": [1], "replace": false}], "meta": {}}).to_string(),
    )
    .unwrap();
    let output = patch(
        dir.path(),
        json!([
            {"op": "set", "query": "entries", "selector": {"key": "id", "equals": "a"}, "value": {"id": "a", "content": "old"}},
            {"op": "set", "query": "entries[0].content", "value": "[\"1.5\", \"2.5\"]"},
            {"op": "set", "query": "meta.answer", "value": 42}
        ]),
    )
    .await;
    assert!(!output.is_error, "{}", text(&output));
    let updated = parsed(dir.path());
    assert_eq!(
        updated["entries"][0],
        json!({"id": "a", "content": ["1.5", "2.5"]})
    );
    assert_eq!(updated["meta"]["answer"], 42);
    assert!(
        text(&output).contains("double-encoded"),
        "lenient conversion should be reported"
    );
}

#[tokio::test]
async fn allowed_keys_is_merge_only_and_checks_every_key_before_io() {
    let dir = tempfile::tempdir().unwrap();
    let original = br#"{"entries":[{"id":"a","content":"old","mechanical":"keep"}]}"#;
    std::fs::write(dir.path().join("spec.json"), original).unwrap();
    let output = patch_with_keys(
        dir.path(),
        json!([{"op": "merge", "query": "entries", "selector": {"key": "id", "equals": "a"}, "value": {"content": "new", "reviewed": null}}]),
        Some(json!(["content", "reviewed"])),
    )
    .await;
    assert!(!output.is_error, "{}", text(&output));
    assert_eq!(parsed(dir.path())["entries"][0]["mechanical"], "keep");

    let before = raw(dir.path());
    let output = patch_with_keys(
        dir.path(),
        json!([
            {"op": "merge", "query": "entries", "selector": {"key": "id", "equals": "a"}, "value": {"content": "first"}},
            {"op": "merge", "query": "entries", "selector": {"key": "id", "equals": "a"}, "value": {"content": "second", "zz_forbidden_secret": "canary"}}
        ]),
        Some(json!(["content"])),
    )
    .await;
    assert!(output.is_error);
    let message = text(&output);
    assert!(message.contains("operation 1"), "{message}");
    assert!(message.contains("allowed_keys"), "{message}");
    assert!(!message.contains("zz_forbidden_secret"), "{message}");
    assert!(!message.contains("canary"), "{message}");
    assert_eq!(raw(dir.path()), before);
    assert_no_tmp(dir.path());

    let output = patch_with_keys(
        dir.path(),
        json!([
            {"op": "merge", "query": "$", "value": {"content": "ok"}},
            {"op": "set", "query": "entries[0].content", "value": "not-allowed-with-keys"}
        ]),
        Some(json!(["content"])),
    )
    .await;
    assert!(output.is_error);
    assert!(text(&output).contains("merge-only"));
    assert_eq!(raw(dir.path()), before);
}

#[tokio::test]
async fn invalid_operation_shapes_aggregate_before_any_filesystem_access() {
    let dir = tempfile::tempdir().unwrap();
    let outside = dir.path().join("outside.json");
    std::fs::write(&outside, b"outside-canary").unwrap();
    let job = dir.path().join("job");
    std::fs::create_dir(&job).unwrap();
    let missing = job.join("does-not-exist.json");
    let args = json!({
        "op": "patch", "path": missing.to_string_lossy(),
        "operations": [
            {"op": "merge", "query": "$", "path": "../outside.json", "value": {"x": 1}},
            {"op": "unknown", "query": "$", "value": {}},
            {"op": "merge", "query": "$", "value": {}},
            {"op": "merge", "query": "$", "value": {"x": 1}, "selector": {"key": "id", "equals": 1}}
        ]
    });
    let output = ToolKind::Json.execute(&args, &ctx(&job)).await;
    assert!(output.is_error);
    let message = text(&output);
    for index in 0..4 {
        assert!(message.contains(&format!("operation {index}")), "{message}");
    }
    assert!(
        !message.contains("No such file"),
        "arguments touched the filesystem: {message}"
    );
    assert!(!message.contains("outside-canary"), "{message}");
    assert_eq!(std::fs::read(&outside).unwrap(), b"outside-canary");
    assert!(!missing.exists());
    assert_no_tmp(&job);
}

#[tokio::test]
async fn operation_count_and_per_operation_path_are_capped_and_rejected() {
    let dir = tempfile::tempdir().unwrap();
    let original = br#"{"a":1}"#;
    std::fs::write(dir.path().join("spec.json"), original).unwrap();
    let too_many = (0..129)
        .map(|_| json!({"op":"merge","query":"$","value":{"x":1}}))
        .collect::<Vec<_>>();
    for operations in [json!([]), json!(too_many)] {
        let output = patch(dir.path(), operations).await;
        assert!(output.is_error);
        assert!(text(&output).contains("1..128"));
        assert_eq!(raw(dir.path()), original);
    }
    let output = patch(
        dir.path(),
        json!([{"op": "merge", "query": "$", "path": "other.json", "value": {"x": 1}}]),
    )
    .await;
    assert!(output.is_error);
    assert!(text(&output).contains("only op/query/value/selector"));
    assert_eq!(raw(dir.path()), original);
    assert!(!dir.path().join("other.json").exists());
}

#[tokio::test]
async fn invalid_merge_and_root_set_reject_without_writing() {
    let dir = tempfile::tempdir().unwrap();
    let original = br#"{"object":{"keep":1},"array":[]}"#;
    std::fs::write(dir.path().join("spec.json"), original).unwrap();

    let output = patch(
        dir.path(),
        json!([
            {"op": "merge", "query": "array", "value": {"x": 1}},
            {"op": "set", "query": "missing.child", "value": 1}
        ]),
    )
    .await;
    assert!(output.is_error);
    let message = text(&output);
    for index in 0..2 {
        assert!(message.contains(&format!("operation {index}")), "{message}");
    }
    assert_eq!(raw(dir.path()), original);

    let output = patch(
        dir.path(),
        json!([
            {"op": "merge", "query": "object", "value": []},
            {"op": "set", "query": "$", "value": {"replacement": true}}
        ]),
    )
    .await;
    assert!(output.is_error);
    let message = text(&output);
    for index in 0..2 {
        assert!(message.contains(&format!("operation {index}")), "{message}");
    }
    assert_eq!(raw(dir.path()), original);
    assert_no_tmp(dir.path());
}

#[tokio::test]
async fn earlier_success_is_never_stored_when_a_later_runtime_operation_fails() {
    let dir = tempfile::tempdir().unwrap();
    let original = br#"{"entries":[{"id":"present","keep":1}],"root":"original"}"#;
    std::fs::write(dir.path().join("spec.json"), original).unwrap();
    let output = patch(
        dir.path(),
        json!([
            {"op": "merge", "query": "$", "value": {"root": "changed-by-first-operation"}},
            {"op": "merge", "query": "entries", "selector": {"key": "id", "equals": "missing"}, "value": {"keep": 2}}
        ]),
    )
    .await;
    assert!(output.is_error);
    assert!(text(&output).contains("operation 1"));
    assert_eq!(raw(dir.path()), original);
    assert_no_tmp(dir.path());
}
