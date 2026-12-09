//! Real CLI coverage for one declared read-only material file.

use std::path::{Path, PathBuf};
use std::process::{Command, Output};

use sha2::{Digest, Sha256};

fn sha256(bytes: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    format!("{:x}", hasher.finalize())
}

fn fixture(path: &Path, responses: serde_json::Value) {
    std::fs::write(
        path,
        serde_json::json!({"responses": responses}).to_string(),
    )
    .unwrap();
}

fn material_args(path: &Path, bytes: &[u8]) -> Vec<String> {
    vec![
        "--material".into(),
        path.to_string_lossy().into_owned(),
        "--material-id".into(),
        "mat-1".into(),
        "--material-sha256".into(),
        sha256(bytes),
        "--material-size-bytes".into(),
        bytes.len().to_string(),
    ]
}

fn run(job: &Path, fixture_path: &Path, tools: &str, material: &[String]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_velites"))
        .args(["--provider", "stub", "--stub-fixture"])
        .arg(fixture_path)
        .args(["--tools", tools])
        .args(material)
        .arg("inspect the declared material")
        .current_dir(job)
        .output()
        .expect("spawn velites")
}

fn cache_layout(root: &Path) -> (PathBuf, PathBuf, PathBuf) {
    let job = root.join("job");
    let cache = root.join("materials_cache/ab");
    std::fs::create_dir_all(&job).unwrap();
    std::fs::create_dir_all(&cache).unwrap();
    (job, cache.join("material"), cache.join("sibling"))
}

#[test]
fn read_and_write_tools_admit_only_the_declared_file_and_keep_it_read_only() {
    let dir = tempfile::tempdir().unwrap();
    let (job, material, sibling) = cache_layout(dir.path());
    let bytes = b"material-bytes";
    std::fs::write(&material, bytes).unwrap();
    std::fs::write(&sibling, b"sibling-secret").unwrap();
    let fixture_path = dir.path().join("fixture.json");
    fixture(
        &fixture_path,
        serde_json::json!([
            {"content": [{"type": "toolCall", "name": "read", "arguments": {"path": material.to_string_lossy()}}]},
            {"content": [{"type": "toolCall", "name": "read", "arguments": {"path": sibling.to_string_lossy()}}]},
            {"content": [{"type": "toolCall", "name": "write", "arguments": {"path": material.to_string_lossy(), "content": "poison"}}]},
            {"content": [{"type": "text", "text": "done"}], "stopReason": "stop"}
        ]),
    );
    let output = run(
        &job,
        &fixture_path,
        "read,write",
        &material_args(&material, bytes),
    );
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let events = String::from_utf8_lossy(&output.stdout);
    assert!(events.contains("material-bytes"), "{events}");
    assert!(!events.contains("sibling-secret"), "{events}");
    assert!(
        events.contains("path escapes the working directory sandbox"),
        "{events}"
    );
    assert_eq!(std::fs::read(&material).unwrap(), bytes);
}

#[test]
fn bash_os_sandbox_reads_one_file_but_denies_sibling_and_mutation() {
    let dir = tempfile::tempdir().unwrap();
    let (job, material, sibling) = cache_layout(dir.path());
    let bytes = b"material-bytes";
    std::fs::write(&material, bytes).unwrap();
    std::fs::write(&sibling, b"sibling-secret").unwrap();
    if velites::sandbox::Sandbox::new(&job, None, &[], false).is_err() {
        return;
    }
    let command = format!(
        "cat '{}'; printf poison >> '{}' || true; cat '{}' || true",
        material.display(),
        material.display(),
        sibling.display()
    );
    let fixture_path = dir.path().join("fixture.json");
    fixture(
        &fixture_path,
        serde_json::json!([
            {"content": [{"type": "toolCall", "name": "bash", "arguments": {"command": command}}]},
            {"content": [{"type": "text", "text": "done"}], "stopReason": "stop"}
        ]),
    );
    let output = run(
        &job,
        &fixture_path,
        "bash",
        &material_args(&material, bytes),
    );
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let events = String::from_utf8_lossy(&output.stdout);
    assert!(events.contains("material-bytes"), "{events}");
    assert!(!events.contains("sibling-secret"), "{events}");
    assert_eq!(std::fs::read(&material).unwrap(), bytes);
}

#[test]
fn startup_rejects_poison_size_drift_and_no_sandbox_bypass() {
    let dir = tempfile::tempdir().unwrap();
    let (job, material, _) = cache_layout(dir.path());
    std::fs::write(&material, b"material-bytes").unwrap();
    let fixture_path = dir.path().join("fixture.json");
    fixture(
        &fixture_path,
        serde_json::json!([{"content": [{"type": "text", "text": "done"}]}]),
    );
    let mut poisoned = material_args(&material, b"material-bytes");
    let index = poisoned
        .iter()
        .position(|part| part == "--material-sha256")
        .unwrap();
    poisoned[index + 1] = "0".repeat(64);
    let output = run(&job, &fixture_path, "read", &poisoned);
    assert!(!output.status.success());
    assert!(String::from_utf8_lossy(&output.stderr).contains("SHA-256"));

    let mut wrong_size = material_args(&material, b"material-bytes");
    let index = wrong_size
        .iter()
        .position(|part| part == "--material-size-bytes")
        .unwrap();
    wrong_size[index + 1] = "13".into();
    assert!(!run(&job, &fixture_path, "read", &wrong_size)
        .status
        .success());

    let output = Command::new(env!("CARGO_BIN_EXE_velites"))
        .args(["--provider", "stub", "--stub-fixture"])
        .arg(&fixture_path)
        .args(["--tools", "read", "--no-sandbox"])
        .args(material_args(&material, b"material-bytes"))
        .arg("inspect")
        .current_dir(&job)
        .output()
        .unwrap();
    assert!(!output.status.success());
    assert!(String::from_utf8_lossy(&output.stderr).contains("read-only cache boundary"));
}
