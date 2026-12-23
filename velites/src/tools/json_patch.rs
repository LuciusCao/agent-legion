//! Atomic directed patches for the `json` tool (#1684).
//!
//! One call reads one file once, strictly parses unique object keys, rehearses
//! an ordered batch on a shadow tree, and writes once only when every operation
//! succeeds. `allowed_keys` is a caller-side typo guard for merge batches, not
//! a host authorization policy. Separate processes retain the JSON tool's
//! whole-document last-writer-wins semantics.

use std::borrow::Cow;
use std::collections::HashSet;

use serde_json::Value;

use super::json::{budget_error, parse_path, read_json, store_json, Segment, MAX_PATH_CHARS};
use super::json_lenient::duplicate_keys::{parse_detecting_duplicate_keys, Decline};
use super::json_lenient::{parse_double_encoded_container, LenientParse};
use super::json_limits::{self, JsonBudget};
use super::{truncate, ToolContext, ToolError, ToolOutput};

const MAX_OPERATIONS: usize = 128;

#[derive(Clone, Copy, PartialEq, Eq)]
enum OperationKind {
    Set,
    Merge,
}

struct Selector<'a> {
    key: &'a str,
    equals: &'a str,
}

enum Query {
    Root,
    Path(Vec<Segment>),
}

struct Operation<'a> {
    kind: OperationKind,
    query: Query,
    selector: Option<Selector<'a>>,
    value: Cow<'a, Value>,
}

struct Plan<'a> {
    operations: Vec<Operation<'a>>,
    parsed_containers: usize,
    declined_oversized: usize,
    declined_lossy: usize,
}

pub(super) fn run(args: &Value, ctx: &ToolContext, path: &str) -> Result<ToolOutput, ToolError> {
    let plan = match parse_plan(args) {
        Ok(plan) => plan,
        Err(errors) => {
            return Err(ToolError::InvalidArgs(display_errors(
                "json patch argument validation failed",
                &errors,
            )))
        }
    };
    let (resolved, raw) = read_json(ctx, path)?;
    let mut root = match parse_detecting_duplicate_keys(&raw) {
        Ok(root) => root,
        Err(Decline::DuplicateKey) => {
            return Err(ToolError::InvalidArgs(format!(
                "{path} contains a duplicate object key; patch requires unique keys at every depth"
            )))
        }
        Err(Decline::Syntax) => {
            return Err(ToolError::InvalidArgs(format!(
                "{path} is not valid JSON for patch"
            )))
        }
    };
    if json_limits::count_nodes(&root, json_limits::MAX_JSON_NODES).is_none() {
        return Err(budget_error(path, JsonBudget::Nodes));
    }

    let mut errors = Vec::new();
    for (index, operation) in plan.operations.iter().enumerate() {
        let before = root.clone();
        let result = apply(&mut root, operation).and_then(|()| {
            json_limits::check_value_size(&root)
                .map_err(|budget| format!("intermediate root exceeds {budget}"))
        });
        if let Err(reason) = result {
            root = before;
            errors.push(format!("operation {index}: {reason}"));
        }
    }
    if !errors.is_empty() {
        return Ok(
            ToolOutput::error(display_errors("json patch failed; file unchanged", &errors))
                .measured(),
        );
    }

    let bytes = store_json(&resolved, &root, path)?;
    let mut message = format!(
        "patched {} operation(s) in {path} (file now {bytes} bytes)",
        plan.operations.len()
    );
    if plan.parsed_containers > 0 {
        message.push_str(&format!(
            " — {} double-encoded container value(s) parsed; wrap container-shaped text in an object to store it literally",
            plan.parsed_containers
        ));
    }
    if plan.declined_oversized > 0 {
        message.push_str(&format!(
            " — {} container-text value(s) stayed literal over the lenient-parse gate",
            plan.declined_oversized
        ));
    }
    if plan.declined_lossy > 0 {
        message.push_str(&format!(
            " — {} container-text value(s) stayed literal because parsing would be lossy",
            plan.declined_lossy
        ));
    }
    Ok(ToolOutput::text(message, false))
}

fn parse_plan(args: &Value) -> Result<Plan<'_>, Vec<String>> {
    let mut errors = Vec::new();
    let Some(object) = args.as_object() else {
        return Err(vec!["patch arguments must be an object".into()]);
    };
    if object
        .keys()
        .any(|key| !matches!(key.as_str(), "op" | "path" | "operations" | "allowed_keys"))
    {
        errors.push("patch accepts only op/path/operations/allowed_keys".into());
    }

    let allowed_keys = match args.get("allowed_keys") {
        None => None,
        Some(Value::Array(keys)) => {
            let mut parsed = HashSet::new();
            for key in keys {
                if let Some(key) = key.as_str() {
                    parsed.insert(key);
                } else {
                    errors.push("allowed_keys must contain only strings".into());
                }
            }
            Some(parsed)
        }
        Some(_) => {
            errors.push("allowed_keys must be an array of strings".into());
            None
        }
    };

    let Some(items) = args.get("operations").and_then(Value::as_array) else {
        errors.push("patch requires an operations array with 1..128 items".into());
        return Err(errors);
    };
    if !(1..=MAX_OPERATIONS).contains(&items.len()) {
        errors.push("operations must contain 1..128 items".into());
        return Err(errors);
    }

    let mut plan = Plan {
        operations: Vec::with_capacity(items.len()),
        parsed_containers: 0,
        declined_oversized: 0,
        declined_lossy: 0,
    };
    for (index, item) in items.iter().enumerate() {
        parse_operation(index, item, allowed_keys.as_ref(), &mut plan, &mut errors);
    }
    if errors.is_empty() {
        Ok(plan)
    } else {
        Err(errors)
    }
}

fn parse_operation<'a>(
    index: usize,
    item: &'a Value,
    allowed_keys: Option<&HashSet<&'a str>>,
    plan: &mut Plan<'a>,
    errors: &mut Vec<String>,
) {
    let prefix = format!("operation {index}: ");
    let Some(object) = item.as_object() else {
        errors.push(format!("{prefix}must be an object"));
        return;
    };
    let mut valid = true;
    if object
        .keys()
        .any(|key| !matches!(key.as_str(), "op" | "query" | "value" | "selector"))
    {
        errors.push(format!("{prefix}accepts only op/query/value/selector"));
        valid = false;
    }

    let kind = match item.get("op").and_then(Value::as_str) {
        Some("set") => Some(OperationKind::Set),
        Some("merge") => Some(OperationKind::Merge),
        _ => {
            errors.push(format!("{prefix}op must be set or merge"));
            valid = false;
            None
        }
    };
    let query = match item.get("query").and_then(Value::as_str) {
        Some("$") => Some(Query::Root),
        Some(query) if query.chars().count() > MAX_PATH_CHARS => {
            errors.push(format!("{prefix}query exceeds the path character limit"));
            valid = false;
            None
        }
        Some(query) => match parse_path(query, "(patch)") {
            Ok(segments) => Some(Query::Path(segments)),
            Err(_) => {
                errors.push(format!("{prefix}query is not a valid JSON path"));
                valid = false;
                None
            }
        },
        None => {
            errors.push(format!("{prefix}query must be a string"));
            valid = false;
            None
        }
    };
    let selector = match parse_selector(item.get("selector"), &prefix, errors) {
        Some(selector) => Some(selector),
        None => {
            if item.get("selector").is_some() {
                valid = false;
            }
            None
        }
    };
    let Some(value) = item.get("value") else {
        errors.push(format!("{prefix}missing field value"));
        return;
    };

    if kind == Some(OperationKind::Set) && matches!(&query, Some(Query::Root)) && selector.is_none()
    {
        errors.push(format!("{prefix}set $ is rejected"));
        valid = false;
    }
    if kind == Some(OperationKind::Set) && allowed_keys.is_some() {
        errors.push(format!(
            "{prefix}allowed_keys is merge-only and cannot accompany set"
        ));
        valid = false;
    }
    if kind == Some(OperationKind::Merge) {
        match value.as_object() {
            Some(merge) if merge.is_empty() => {
                errors.push(format!("{prefix}merge value must not be empty"));
                valid = false;
            }
            Some(merge) => {
                if let Some(allowed) = allowed_keys {
                    if merge.keys().any(|key| !allowed.contains(key.as_str())) {
                        errors.push(format!("{prefix}merge contains a key outside allowed_keys"));
                        valid = false;
                    }
                }
            }
            None => {
                errors.push(format!("{prefix}merge value must be an object"));
                valid = false;
            }
        }
    }
    if let Err(budget) = json_limits::check_value_size(value) {
        errors.push(format!("{prefix}value exceeds {budget}"));
        valid = false;
    }

    let mut normalized = Cow::Borrowed(value);
    if kind == Some(OperationKind::Set) {
        match parse_double_encoded_container(value) {
            LenientParse::Container(container) => {
                plan.parsed_containers += 1;
                normalized = Cow::Owned(container);
            }
            LenientParse::NotCandidate => {}
            LenientParse::Declined { oversized: true } => plan.declined_oversized += 1,
            LenientParse::Declined { oversized: false } => plan.declined_lossy += 1,
        }
        if let Err(budget) = json_limits::check_value_size(normalized.as_ref()) {
            errors.push(format!("{prefix}normalized value exceeds {budget}"));
            valid = false;
        }
    }
    if valid {
        plan.operations.push(Operation {
            kind: kind.expect("valid operation kind"),
            query: query.expect("valid operation query"),
            selector,
            value: normalized,
        });
    }
}

fn parse_selector<'a>(
    value: Option<&'a Value>,
    prefix: &str,
    errors: &mut Vec<String>,
) -> Option<Selector<'a>> {
    let value = value?;
    let Some(object) = value.as_object() else {
        errors.push(format!("{prefix}selector must be an object"));
        return None;
    };
    if object.len() != 2
        || object
            .keys()
            .any(|key| !matches!(key.as_str(), "key" | "equals"))
    {
        errors.push(format!("{prefix}selector accepts only key and equals"));
        return None;
    }
    match (
        object.get("key").and_then(Value::as_str),
        object.get("equals").and_then(Value::as_str),
    ) {
        (Some(key), Some(equals)) => Some(Selector { key, equals }),
        _ => {
            errors.push(format!("{prefix}selector key and equals must be strings"));
            None
        }
    }
}

fn apply(root: &mut Value, operation: &Operation<'_>) -> Result<(), String> {
    if let Some(selector) = &operation.selector {
        let array = match &operation.query {
            Query::Root => &*root,
            Query::Path(segments) => resolve_path(root, segments)?,
        };
        let items = array
            .as_array()
            .ok_or_else(|| "selector query must resolve to an array".to_string())?;
        let mut matches = items.iter().enumerate().filter(|(_, item)| {
            item.as_object()
                .and_then(|object| object.get(selector.key))
                .and_then(Value::as_str)
                == Some(selector.equals)
        });
        let first = matches.next().map(|(index, _)| index);
        let match_count = usize::from(first.is_some()) + matches.count();
        if match_count != 1 {
            return Err(format!(
                "selector requires exactly one match (matches={match_count} array_len={})",
                items.len()
            ));
        }
        let selected = first.expect("exactly one match");
        let array = match &operation.query {
            Query::Root => root,
            Query::Path(segments) => resolve_path_mut(root, segments)?,
        };
        let items = array
            .as_array_mut()
            .ok_or_else(|| "selector query must resolve to an array".to_string())?;
        return apply_value(&mut items[selected], operation);
    }

    match operation.kind {
        OperationKind::Set => {
            let Query::Path(segments) = &operation.query else {
                return Err("set $ is rejected".into());
            };
            let (last, parents) = segments.split_last().expect("non-empty parsed path");
            let parent = resolve_path_mut(root, parents)?;
            match parent {
                Value::Object(map) => {
                    map.insert(last.key.clone(), operation.value.as_ref().clone());
                    Ok(())
                }
                Value::Array(items) => {
                    let Some(index) = last.index else {
                        return Err("array target requires an index".into());
                    };
                    let len = items.len();
                    let target = items
                        .get_mut(index)
                        .ok_or_else(|| format!("array index out of bounds (array_len={len})"))?;
                    *target = operation.value.as_ref().clone();
                    Ok(())
                }
                _ => Err("path walks through a scalar".into()),
            }
        }
        OperationKind::Merge => {
            let target = match &operation.query {
                Query::Root => root,
                Query::Path(segments) => resolve_path_mut(root, segments)?,
            };
            apply_value(target, operation)
        }
    }
}

fn apply_value(target: &mut Value, operation: &Operation<'_>) -> Result<(), String> {
    match operation.kind {
        OperationKind::Set => {
            *target = operation.value.as_ref().clone();
            Ok(())
        }
        OperationKind::Merge => {
            let target = target
                .as_object_mut()
                .ok_or_else(|| "merge target must be an object".to_string())?;
            let merge = operation
                .value
                .as_object()
                .expect("merge object checked during argument parsing");
            for (key, value) in merge {
                target.insert(key.clone(), value.clone());
            }
            Ok(())
        }
    }
}

fn resolve_path<'a>(mut cursor: &'a Value, segments: &[Segment]) -> Result<&'a Value, String> {
    for segment in segments {
        cursor = match cursor {
            Value::Object(map) => map
                .get(&segment.key)
                .ok_or_else(|| "key not found".to_string())?,
            Value::Array(items) => {
                let index = segment
                    .index
                    .ok_or_else(|| "array segment requires an index".to_string())?;
                let len = items.len();
                items
                    .get(index)
                    .ok_or_else(|| format!("array index out of bounds (array_len={len})"))?
            }
            _ => return Err("path walks through a scalar".into()),
        };
    }
    Ok(cursor)
}

fn resolve_path_mut<'a>(
    mut cursor: &'a mut Value,
    segments: &[Segment],
) -> Result<&'a mut Value, String> {
    for segment in segments {
        cursor = match cursor {
            Value::Object(map) => map
                .get_mut(&segment.key)
                .ok_or_else(|| "key not found".to_string())?,
            Value::Array(items) => {
                let index = segment
                    .index
                    .ok_or_else(|| "array segment requires an index".to_string())?;
                let len = items.len();
                items
                    .get_mut(index)
                    .ok_or_else(|| format!("array index out of bounds (array_len={len})"))?
            }
            _ => return Err("path walks through a scalar".into()),
        };
    }
    Ok(cursor)
}

fn display_errors(heading: &str, errors: &[String]) -> String {
    let full = format!("{heading}:\n{}", errors.join("\n"));
    truncate::truncate_head(&full).content
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rename_failure_cleans_the_temp_file_and_preserves_source_bytes() {
        let dir = tempfile::tempdir().unwrap();
        let target = dir.path().join("spec.json");
        let backup = dir.path().join("backup.json");
        let original = br#"{"source":"bytes","padding":[1,2,3]}"#;
        std::fs::write(&target, original).unwrap();
        std::fs::rename(&target, &backup).unwrap();
        std::fs::create_dir(&target).unwrap();

        let result = store_json(
            &target,
            &serde_json::json!({"replacement": true}),
            "spec.json",
        );
        assert!(
            result.is_err(),
            "renaming a file over a directory must fail"
        );
        assert!(std::fs::read_dir(dir.path()).unwrap().all(|entry| {
            !entry
                .unwrap()
                .file_name()
                .to_string_lossy()
                .contains(".velites-tmp-")
        }));
        std::fs::remove_dir(&target).unwrap();
        std::fs::rename(&backup, &target).unwrap();
        assert_eq!(std::fs::read(&target).unwrap(), original);
    }

    #[test]
    #[ignore = "explicit 4 MiB dense-object strict-parser CPU/RSS probe"]
    fn strict_duplicate_parser_dense_object_probe() {
        let started = std::time::Instant::now();
        let mut source = String::from("{");
        for index in 0.. {
            let entry = format!("\"unique-key-{index}\":{index},");
            if source.len() + entry.len() + 1 > 4 * 1024 * 1024 {
                break;
            }
            source.push_str(&entry);
        }
        source.pop();
        source.push('}');
        let root = match parse_detecting_duplicate_keys(&source) {
            Ok(root) => root,
            Err(_) => panic!("dense unique-key object must parse"),
        };
        let over_budget = json_limits::count_nodes(&root, json_limits::MAX_JSON_NODES).is_none();
        assert!(
            over_budget,
            "probe should exercise the over-budget worst shape"
        );
        eprintln!(
            "strict duplicate parser: bytes={} elapsed={:?} nodes=>300000",
            source.len(),
            started.elapsed()
        );
    }
}
