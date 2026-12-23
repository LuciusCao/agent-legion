//! Patch-specific strict parsing and budget regressions (#1684/#637).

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

fn raw(cwd: &std::path::Path) -> Vec<u8> {
    std::fs::read(cwd.join("spec.json")).unwrap()
}

fn assert_no_tmp(cwd: &std::path::Path) {
    assert!(std::fs::read_dir(cwd).unwrap().all(|entry| {
        !entry
            .unwrap()
            .file_name()
            .to_string_lossy()
            .contains(".velites-tmp-")
    }));
}

#[tokio::test]
async fn every_value_is_budgeted_before_the_file_is_read() {
    let dir = tempfile::tempdir().unwrap();
    let missing = dir.path().join("missing.json");
    let args = json!({
        "op": "patch", "path": missing,
        "operations": [
            {"op": "set", "query": "a", "value": "x".repeat(4 * 1024 * 1024 + 1)},
            {"op": "set", "query": "b", "value": vec![1; 300_001]}
        ]
    });
    let output = ToolKind::Json.execute(&args, &ctx(dir.path())).await;
    assert!(output.is_error);
    let message = text(&output);
    assert!(message.contains("operation 0"), "{message}");
    assert!(message.contains("operation 1"), "{message}");
    assert!(message.contains("4MB"), "{message}");
    assert!(message.contains("300000 nodes"), "{message}");
    assert!(
        !message.contains("No such file"),
        "value checks must precede IO: {message}"
    );
}

#[tokio::test]
async fn intermediate_compact_byte_overrun_fails_even_if_a_later_op_shrinks() {
    let dir = tempfile::tempdir().unwrap();
    let original = format!(
        "{{\"keep\":\"{}\",\"payload\":\"small\"}}",
        "k".repeat(2 * 1024 * 1024)
    );
    std::fs::write(dir.path().join("spec.json"), &original).unwrap();
    let output = patch(
        dir.path(),
        json!([
            {"op": "set", "query": "payload", "value": "v".repeat(3 * 1024 * 1024)},
            {"op": "set", "query": "payload", "value": "small"}
        ]),
    )
    .await;
    assert!(
        output.is_error,
        "checking only the final root would accept this batch"
    );
    let message = text(&output);
    assert!(message.contains("operation 0"), "{message}");
    assert!(message.contains("whole-file limit"), "{message}");
    assert_eq!(raw(dir.path()), original.as_bytes());
    assert_no_tmp(dir.path());
}

#[tokio::test]
async fn intermediate_node_overrun_fails_even_if_a_later_op_shrinks() {
    let dir = tempfile::tempdir().unwrap();
    let original = format!("{{\"keep\":[{}],\"add\":[]}}", vec!["1"; 200_001].join(","));
    std::fs::write(dir.path().join("spec.json"), &original).unwrap();
    let output = patch(
        dir.path(),
        json!([
            {"op": "set", "query": "add", "value": vec![1; 200_001]},
            {"op": "set", "query": "add", "value": []}
        ]),
    )
    .await;
    assert!(
        output.is_error,
        "checking only the final root would accept this batch"
    );
    let message = text(&output);
    assert!(message.contains("operation 0"), "{message}");
    assert!(message.contains("300000 nodes"), "{message}");
    assert_eq!(raw(dir.path()), original.as_bytes());
    assert_no_tmp(dir.path());
}

#[tokio::test]
async fn in_bounds_grow_then_shrink_succeeds_and_compacts_once() {
    let dir = tempfile::tempdir().unwrap();
    std::fs::write(
        dir.path().join("spec.json"),
        json!({"keep": "k", "payload": "small", "other": {"mechanical": true}}).to_string(),
    )
    .unwrap();
    let output = patch(
        dir.path(),
        json!([
            {"op": "set", "query": "payload", "value": "v".repeat(1024 * 1024)},
            {"op": "set", "query": "payload", "value": "small"},
            {"op": "merge", "query": "other", "value": {"reviewed": true}}
        ]),
    )
    .await;
    assert!(!output.is_error, "{}", text(&output));
    let updated: Value = serde_json::from_slice(&raw(dir.path())).unwrap();
    assert_eq!(updated["payload"], "small");
    assert_eq!(
        updated["other"],
        json!({"mechanical": true, "reviewed": true})
    );
    assert!(!raw(dir.path()).contains(&b'\n'));
    assert_no_tmp(dir.path());
}

#[tokio::test]
async fn failed_over_budget_merge_is_undone_before_later_operations() {
    let dir = tempfile::tempdir().unwrap();
    let original = format!("{{\"keep\":\"{}\"}}", "k".repeat(1024 * 1024));
    std::fs::write(dir.path().join("spec.json"), &original).unwrap();
    let output = patch(
        dir.path(),
        json!([
            {"op": "merge", "query": "$", "value": {"huge": {"field": 0, "pad": "v".repeat(3 * 1024 * 1024)}}},
            {"op": "set", "query": "huge.field", "value": 1}
        ]),
    )
    .await;
    assert!(output.is_error);
    let message = text(&output);
    assert!(message.contains("operation 0"), "{message}");
    assert!(
        message.contains("operation 1"),
        "the batch must continue after undo: {message}"
    );
    assert!(
        message.contains("not found"),
        "operation 1 must see the undone tree: {message}"
    );
    assert_eq!(raw(dir.path()), original.as_bytes());
    assert_no_tmp(dir.path());
}

#[tokio::test]
async fn patch_rejects_duplicate_keys_at_every_depth_without_touching_raw_bytes() {
    let cases = [
        r#"{"a":1,"a":2}"#,
        r#"{"outer":{"a":1,"a":2}}"#,
        r#"{"outer":[{"a":1,"a":2}]}"#,
        r#"{"a":1,"\u0061":2}"#,
    ];
    for source in cases {
        let dir = tempfile::tempdir().unwrap();
        std::fs::write(dir.path().join("spec.json"), source).unwrap();
        let output = patch(
            dir.path(),
            json!([{"op": "merge", "query": "$", "value": {"x": 1}}]),
        )
        .await;
        assert!(output.is_error, "duplicate source must fail: {source}");
        assert!(text(&output).contains("duplicate object key"), "{source}");
        assert_eq!(raw(dir.path()), source.as_bytes(), "{source}");
        assert_no_tmp(dir.path());
    }
}

#[tokio::test]
async fn all_runtime_failures_are_aggregated_within_the_existing_display_budget() {
    let dir = tempfile::tempdir().unwrap();
    let original = br#"{"entries":[{"id":"present"}]}"#;
    std::fs::write(dir.path().join("spec.json"), original).unwrap();
    let operations = (0..128)
        .map(|_| json!({"op":"merge","query":"entries","selector":{"key":"id","equals":"absent-secret"},"value":{"x":1}}))
        .collect::<Vec<_>>();
    let output = patch(dir.path(), json!(operations)).await;
    assert!(output.is_error);
    let message = text(&output);
    assert!(message.contains("operation 0"), "{message}");
    assert!(
        message.contains("operation 127"),
        "aggregation must not fail fast: {message}"
    );
    assert_eq!(message.matches("matches=0").count(), 128, "{message}");
    assert!(output.output_bytes <= 50 * 1024, "aggregate exceeded 50KB");
    assert!(!message.contains("absent-secret"));
    assert_eq!(raw(dir.path()), original);
    assert_no_tmp(dir.path());
}

#[tokio::test]
async fn growing_regular_file_is_rejected_without_changing_its_grown_bytes() {
    let dir = tempfile::tempdir().unwrap();
    let original = br#"{"a":1}"#;
    std::fs::write(dir.path().join("spec.json"), original).unwrap();
    use std::io::Write;
    let mut file = std::fs::OpenOptions::new()
        .append(true)
        .open(dir.path().join("spec.json"))
        .unwrap();
    file.write_all(&vec![b' '; 4 * 1024 * 1024]).unwrap();
    drop(file);
    let grown = raw(dir.path());
    assert!(grown.len() > 4 * 1024 * 1024);
    let output = patch(
        dir.path(),
        json!([{"op": "merge", "query": "$", "value": {"x": 1}}]),
    )
    .await;
    assert!(output.is_error);
    assert!(text(&output).contains("4MB"));
    assert_eq!(raw(dir.path()), grown);
    assert_no_tmp(dir.path());
}

#[cfg(unix)]
#[tokio::test]
async fn fifo_over_cap_is_rejected_by_the_bounded_read_without_a_temp_file() {
    use std::io::Write;
    use std::os::unix::fs::OpenOptionsExt;

    let dir = tempfile::tempdir().unwrap();
    let fifo = dir.path().join("spec.json");
    let cpath = std::ffi::CString::new(fifo.as_os_str().as_encoded_bytes()).unwrap();
    assert_eq!(unsafe { libc::mkfifo(cpath.as_ptr(), 0o600) }, 0);
    let writer_fifo = fifo.clone();
    let writer = std::thread::spawn(move || {
        let mut file = loop {
            match std::fs::OpenOptions::new()
                .write(true)
                .custom_flags(libc::O_NONBLOCK)
                .open(&writer_fifo)
            {
                Ok(file) => break file,
                Err(error) if error.raw_os_error() == Some(libc::ENXIO) => {
                    std::thread::sleep(std::time::Duration::from_millis(5));
                }
                Err(error) => panic!("FIFO open failed: {error}"),
            }
        };
        let chunk = vec![b'x'; 64 * 1024];
        file.write_all(b"{\"data\":\"").unwrap();
        let mut total = 0usize;
        while total < 5 * 1024 * 1024 {
            match file.write(&chunk) {
                Ok(written) => total += written,
                Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                    std::thread::yield_now();
                }
                Err(error) if error.kind() == std::io::ErrorKind::BrokenPipe => break,
                Err(error) => panic!("FIFO write failed: {error}"),
            }
        }
    });
    let output = patch(
        dir.path(),
        json!([{"op": "merge", "query": "$", "value": {"x": 1}}]),
    )
    .await;
    writer.join().unwrap();
    assert!(output.is_error);
    let message = text(&output);
    assert!(
        message.contains("exceeds the 4MB whole-file limit"),
        "{message}"
    );
    assert!(message.contains("growing/FIFO"), "{message}");
    assert_no_tmp(dir.path());
}

#[tokio::test]
async fn merge_value_budget_is_checked_before_any_filesystem_access() {
    let dir = tempfile::tempdir().unwrap();
    let missing = dir.path().join("missing.json");
    let output = ToolKind::Json
        .execute(
            &json!({
                "op":"patch", "path":missing,
                "operations":[{"op":"merge","query":"$","value":{"pad":"x".repeat(4 * 1024 * 1024 + 1)}}]
            }),
            &ctx(dir.path()),
        )
        .await;
    assert!(output.is_error);
    let message = text(&output);
    assert!(message.contains("operation 0"), "{message}");
    assert!(message.contains("4MB"), "{message}");
    assert!(
        !message.contains("No such file"),
        "merge value check touched FS: {message}"
    );
}
