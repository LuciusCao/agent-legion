//! Filesystem-confinement and atomicity attacks for directed patch (#1684).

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

async fn patch(cwd: &std::path::Path, path: &str) -> ToolOutput {
    ToolKind::Json
        .execute(
            &json!({
                "op": "patch", "path": path,
                "operations": [{"op": "merge", "query": "$", "value": {"patched": true}}]
            }),
            &ctx(cwd),
        )
        .await
}

#[tokio::test]
async fn relative_absolute_and_directory_symlink_escapes_preserve_outside_bytes() {
    let dir = tempfile::tempdir().unwrap();
    let job = dir.path().join("job");
    let outside = dir.path().join("outside");
    std::fs::create_dir(&job).unwrap();
    std::fs::create_dir(&outside).unwrap();
    let target = outside.join("target.json");
    let original = br#"{"secret":"outside-canary"}"#;
    std::fs::write(&target, original).unwrap();

    for path in [
        "../outside/target.json".to_string(),
        target.to_string_lossy().into_owned(),
    ] {
        let output = patch(&job, &path).await;
        assert!(output.is_error, "escape must fail: {path}");
        assert!(text(&output).contains("escapes the working directory"));
        assert_eq!(std::fs::read(&target).unwrap(), original);
    }

    #[cfg(unix)]
    {
        std::os::unix::fs::symlink(&outside, job.join("linked")).unwrap();
        let output = patch(&job, "linked/target.json").await;
        assert!(output.is_error);
        assert!(text(&output).contains("escapes the working directory"));
        assert_eq!(std::fs::read(&target).unwrap(), original);
    }
    assert!(std::fs::read_dir(&job).unwrap().all(|entry| {
        !entry
            .unwrap()
            .file_name()
            .to_string_lossy()
            .contains(".velites-tmp-")
    }));
}

#[cfg(unix)]
#[tokio::test]
async fn planted_tmp_symlink_cannot_redirect_a_successful_patch() {
    let dir = tempfile::tempdir().unwrap();
    let job = dir.path().join("job");
    std::fs::create_dir(&job).unwrap();
    let outside = dir.path().join("outside.json");
    std::fs::write(&outside, b"outside-canary").unwrap();
    let original = br#"{"entries":[{"id":"a","content":"old","mechanical":1}]}"#;
    std::fs::write(job.join("spec.json"), original).unwrap();
    std::os::unix::fs::symlink(&outside, job.join("spec.json.velites-tmp")).unwrap();

    let output = patch(&job, "spec.json").await;
    assert!(!output.is_error, "{}", text(&output));
    assert_eq!(std::fs::read(&outside).unwrap(), b"outside-canary");
    let updated: Value =
        serde_json::from_slice(&std::fs::read(job.join("spec.json")).unwrap()).unwrap();
    assert_eq!(updated["patched"], true);
    assert_eq!(updated["entries"][0]["mechanical"], 1);
}

#[tokio::test]
async fn invalid_batch_neither_creates_temp_files_nor_changes_sibling_bytes() {
    let dir = tempfile::tempdir().unwrap();
    let original = br#"{"entries":[{"id":"a"}],"keep":"original"}"#;
    let other = br#"{"other":"canary"}"#;
    std::fs::write(dir.path().join("spec.json"), original).unwrap();
    std::fs::write(dir.path().join("other.json"), other).unwrap();
    let output = ToolKind::Json
        .execute(
            &json!({
                "op": "patch", "path": "spec.json",
                "operations": [
                    {"op": "merge", "query": "$", "value": {"would_change": true}},
                    {"op": "merge", "query": "$", "path": "other.json", "value": {"attack": true}}
                ]
            }),
            &ctx(dir.path()),
        )
        .await;
    assert!(output.is_error);
    assert_eq!(
        std::fs::read(dir.path().join("spec.json")).unwrap(),
        original
    );
    assert_eq!(std::fs::read(dir.path().join("other.json")).unwrap(), other);
    assert!(std::fs::read_dir(dir.path()).unwrap().all(|entry| {
        !entry
            .unwrap()
            .file_name()
            .to_string_lossy()
            .contains(".velites-tmp-")
    }));
}

#[test]
fn json_store_stays_wired_to_the_shared_atomic_write_primitive() {
    let source = include_str!("../src/tools/json.rs");
    assert!(
        source.contains("atomic_write(resolved, text.as_bytes())"),
        "store_json must not regress to direct truncate/write"
    );
}
