//! Explicit resource probes for #1684. These print measurements, not timing assertions.

use serde_json::json;
use velites::tools::{ToolContext, ToolKind};

fn ctx(cwd: &std::path::Path) -> ToolContext {
    ToolContext {
        cwd: cwd.canonicalize().unwrap(),
        cancel: velites::cancel::CancelToken::default(),
        sandbox: None,
        read_roots: Vec::new(),
        skill_dirs: Vec::new(),
    }
}

#[tokio::test]
#[ignore = "explicit 128-operation/300k-node CPU and RSS probe"]
async fn patch_128_operations_on_near_300k_node_root() {
    let dir = tempfile::tempdir().unwrap();
    let source = format!(
        "{{\"data\":[{}],\"marker\":0}}",
        vec!["1"; 299_000].join(",")
    );
    std::fs::write(dir.path().join("spec.json"), source).unwrap();
    let operations = (0..128)
        .map(|index| json!({"op":"set","query":"marker","value":index}))
        .collect::<Vec<_>>();
    let started = std::time::Instant::now();
    let output = ToolKind::Json
        .execute(
            &json!({"op":"patch","path":"spec.json","operations":operations}),
            &ctx(dir.path()),
        )
        .await;
    assert!(!output.is_error, "{output:?}");
    eprintln!(
        "128 ops / near-300k-node root: elapsed={:?}",
        started.elapsed()
    );
    let updated: serde_json::Value =
        serde_json::from_slice(&std::fs::read(dir.path().join("spec.json")).unwrap()).unwrap();
    assert_eq!(updated["marker"], 127);
}
