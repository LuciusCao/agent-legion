//! Real-binary/stub-provider directed-patch verticals and process atomicity (#1684).

use std::path::Path;
use std::process::{Command, Output};

fn write(path: impl AsRef<Path>, content: impl AsRef<[u8]>) {
    std::fs::write(path, content).unwrap();
}

fn run(cwd: &Path, fixture: &str) -> Output {
    Command::new(env!("CARGO_BIN_EXE_velites"))
        .args([
            "--provider",
            "stub",
            "--stub-fixture",
            fixture,
            "--tools",
            "read,write,bash,json",
            "--no-sandbox",
            "@prompt.md",
            "Execute the attached node instructions.",
        ])
        .current_dir(cwd)
        .output()
        .unwrap()
}

fn tool_events(output: &Output) -> Vec<serde_json::Value> {
    String::from_utf8_lossy(&output.stdout)
        .lines()
        .filter(|line| !line.trim().is_empty())
        .map(|line| serde_json::from_str::<serde_json::Value>(line).unwrap())
        .filter(|event| event["type"] == "tool_execution_end")
        .collect()
}

#[test]
fn model_tool_calls_patch_then_verify_the_local_value_with_get() {
    let dir = tempfile::tempdir().unwrap();
    write(
        dir.path().join("prompt.md"),
        "Patch by id, then check only the patched element.",
    );
    write(
        dir.path().join("spec.json"),
        br#"{"entries":[{"id":"a","content":"old","mechanical":"keep"},{"id":"b","content":"neighbor"}]}"#,
    );
    write(
        dir.path().join("fixture.json"),
        r#"{"responses":[
          {"content":[{"type":"toolCall","name":"json","arguments":{
            "op":"patch","path":"spec.json","allowed_keys":["content","reviewed"],
            "operations":[{"op":"merge","query":"entries","selector":{"key":"id","equals":"a"},"value":{"content":"new","reviewed":true}}]
          }}]},
          {"content":[{"type":"toolCall","name":"json","arguments":{
            "op":"get","path":"spec.json","query":"entries[0]"
          }}]},
          {"content":[{"type":"text","text":"done"}],"stopReason":"stop"}
        ]}"#,
    );
    let output = run(dir.path(), "fixture.json");
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let events = tool_events(&output);
    assert_eq!(events.len(), 2);
    assert!(events.iter().all(|event| event["toolName"] == "json"));
    assert!(
        events.iter().all(|event| event["isError"] == false),
        "{events:?}"
    );
    let checked = events[1]["result"]["content"][0]["text"].as_str().unwrap();
    let value: serde_json::Value = serde_json::from_str(checked).unwrap();
    assert_eq!(value["content"], "new");
    assert_eq!(value["mechanical"], "keep");
    assert_eq!(value["reviewed"], true);
    let updated: serde_json::Value =
        serde_json::from_slice(&std::fs::read(dir.path().join("spec.json")).unwrap()).unwrap();
    assert_eq!(updated["entries"][1]["content"], "neighbor");
}

#[test]
fn concurrent_processes_leave_exactly_one_complete_parseable_batch() {
    let dir = tempfile::tempdir().unwrap();
    write(dir.path().join("prompt.md"), "Patch the shared document.");
    write(
        dir.path().join("spec.json"),
        serde_json::to_string(
            &serde_json::json!({"batch":"initial","payload":{"owner":"initial"},"keep":true}),
        )
        .unwrap(),
    );
    for name in ["a", "b"] {
        let fixture = serde_json::json!({"responses":[
            {"content":[{"type":"toolCall","name":"json","arguments":{
                "op":"patch","path":"spec.json","operations":[
                    {"op":"set","query":"batch","value":name},
                    {"op":"set","query":"payload","value":{"owner":name,"blob":"x".repeat(4096)}}
                ]
            }}]},
            {"content":[{"type":"text","text":"done"}],"stopReason":"stop"}
        ]});
        write(dir.path().join(format!("{name}.json")), fixture.to_string());
    }
    let mut children: Vec<_> = ["a", "b"]
        .into_iter()
        .map(|name| {
            Command::new(env!("CARGO_BIN_EXE_velites"))
                .args([
                    "--provider",
                    "stub",
                    "--stub-fixture",
                    &format!("{name}.json"),
                    "--tools",
                    "json",
                    "--no-sandbox",
                    "@prompt.md",
                    "Execute the attached node instructions.",
                ])
                .current_dir(dir.path())
                .stdout(std::process::Stdio::piped())
                .stderr(std::process::Stdio::piped())
                .spawn()
                .unwrap()
        })
        .collect();
    let b = children.pop().unwrap().wait_with_output().unwrap();
    let a = children.pop().unwrap().wait_with_output().unwrap();
    for output in [&a, &b] {
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
        let events = tool_events(output);
        assert_eq!(events.len(), 1);
        assert_eq!(events[0]["isError"], false, "{events:?}");
    }
    let raw = std::fs::read(dir.path().join("spec.json")).unwrap();
    let parsed: serde_json::Value = serde_json::from_slice(&raw).unwrap();
    let expected: Vec<serde_json::Value> = ["a", "b"]
        .into_iter()
        .map(|name| {
            serde_json::json!({
                "batch":name,"payload":{"owner":name,"blob":"x".repeat(4096)},"keep":true
            })
        })
        .collect();
    assert!(expected.contains(&parsed), "torn or mixed batch: {parsed}");
    assert_eq!(raw, serde_json::to_vec(&parsed).unwrap());
    assert!(std::fs::read_dir(dir.path()).unwrap().all(|entry| {
        !entry
            .unwrap()
            .file_name()
            .to_string_lossy()
            .contains(".velites-tmp-")
    }));
}
