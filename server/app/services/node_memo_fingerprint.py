"""Versioned exact fingerprints and fail-closed support rules for code memoization.

The payload never contains secret values. Secret-bearing fields and connection
credentials are represented only by their vault reference and random revision.
Canonical JSON sorts object keys, preserves array order, rejects non-finite
numbers, and distinguishes nulls, booleans, integers, and floats.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from server.app.workflows.validation_view import safe_relative

FINGERPRINT_VERSION = 1
MEMO_AUDIT_KEY = "_node_memo"
MEMO_AUDIT_VERSION = 1
_HASH = re.compile(r"[0-9a-f]{64}")
_REF = re.compile(r"sha256:([0-9a-f]{64})")


@dataclass(frozen=True)
class NodeMemoFingerprint:
    workspace_id: str
    node_key: str
    code_hash: str
    input_hash: str
    effective_config_hash: str
    fingerprint_hash: str
    fingerprint_version: int = FINGERPRINT_VERSION

    def event_metadata(self, event: str, *, reason: str = "") -> dict[str, Any]:
        return {
            "event": event,
            "workspace_id": self.workspace_id,
            "node_key": self.node_key,
            "fingerprint_version": self.fingerprint_version,
            "fingerprint_hash": self.fingerprint_hash,
            "code_hash": self.code_hash,
            "input_hash": self.input_hash,
            "effective_config_hash": self.effective_config_hash,
            "reason": reason,
        }


@dataclass(frozen=True)
class MemoSupport:
    supported: bool
    reason: str = ""


def canonical_json(value: Any) -> str:
    """Stable JSON encoding; non-JSON values and NaN/Infinity fail closed."""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _json_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _valid_hash(value: Any) -> str:
    if not isinstance(value, str) or _HASH.fullmatch(value) is None:
        raise ValueError("memo identities require lowercase SHA-256 digests")
    return value


def normalize_input_refs(
    refs: Mapping[str, Any] | Iterable[tuple[str, Any]],
) -> tuple[dict[str, str], ...]:
    """Canonical form of the dispatch-stage refs (normalized name, raw sha256).

    Duplicate aliases collapse at the normalized name with first-wins semantics,
    matching ``stage_agent_inputs``. Only persisted CAS identities are accepted;
    URLs and mutable object-storage descriptors are not fingerprint inputs.
    """
    items = refs.items() if isinstance(refs, Mapping) else refs
    normalized: dict[str, str] = {}
    for raw_name, raw_ref in items:
        name = safe_relative(str(raw_name))
        if name is None or name in normalized:
            continue
        match = _REF.fullmatch(str(raw_ref)) if isinstance(raw_ref, str) else None
        if match is None:
            raise ValueError("memo inputs require frozen sha256 refs")
        normalized[name] = match.group(1)
    return tuple({"name": name, "sha256": normalized[name]} for name in sorted(normalized))


def declared_input_names(inputs: Iterable[str]) -> tuple[str, ...]:
    names: dict[str, None] = {}
    for raw_name in inputs:
        name = safe_relative(str(raw_name))
        if name is None:
            raise ValueError("memo declarations contain an unsafe input name")
        names.setdefault(name)
    return tuple(sorted(names))


def stage_local_input_refs(job_dir: Path, inputs: Iterable[str]) -> tuple[tuple[str, str], ...]:
    """Freeze local input bytes once, before sandbox execution.

    This is the local code pool's counterpart of ``stage_agent_inputs``: the
    same normalized-name dedup and sha256 of uncompressed bytes. No completion
    path re-reads these files to repair a fingerprint.
    """
    refs: dict[str, str] = {}
    for raw_name in inputs:
        name = safe_relative(str(raw_name))
        if name is None or name in refs:
            continue
        digest = hashlib.sha256((job_dir / name).read_bytes()).hexdigest()
        refs[name] = f"sha256:{digest}"
    return tuple(sorted(refs.items()))


def manifest_input_refs(manifest: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    refs = manifest.get("input_artifacts") or {}
    if not isinstance(refs, Mapping):
        return ()
    return tuple(sorted((str(name), str(ref)) for name, ref in refs.items()))


def build_fingerprint(
    *,
    workspace_id: str,
    node_key: str,
    code_hash: str,
    input_refs: Mapping[str, Any] | Iterable[tuple[str, Any]],
    effective_config: Mapping[str, Any],
) -> NodeMemoFingerprint:
    if not workspace_id or not node_key:
        raise ValueError("memo fingerprints require workspace and node identities")
    normalized_inputs = normalize_input_refs(input_refs)
    input_hash = _json_hash(list(normalized_inputs))
    effective_config_hash = _json_hash(dict(effective_config))
    validated_code_hash = _valid_hash(code_hash)
    identity = {
        "fingerprint_version": FINGERPRINT_VERSION,
        "workspace_id": workspace_id,
        "node_key": node_key,
        "code_hash": validated_code_hash,
        "input_hash": input_hash,
        "effective_config_hash": effective_config_hash,
    }
    return NodeMemoFingerprint(
        workspace_id=workspace_id,
        node_key=node_key,
        code_hash=validated_code_hash,
        input_hash=input_hash,
        effective_config_hash=effective_config_hash,
        fingerprint_hash=_json_hash(identity),
    )


_NON_DETERMINISTIC_IMPORTS = frozenset(
    {"random", "time", "datetime", "uuid", "secrets", "subprocess", "socket", "importlib"}
)
_NON_DETERMINISTIC_CALLS = frozenset(
    {
        "random",
        "randint",
        "randrange",
        "randbytes",
        "getrandbits",
        "uuid1",
        "uuid3",
        "uuid4",
        "uuid5",
        "now",
        "today",
        "utcnow",
        "time",
        "time_ns",
        "monotonic",
        "monotonic_ns",
        "perf_counter",
        "perf_counter_ns",
        "urandom",
        "token_bytes",
        "token_hex",
        "token_urlsafe",
        "eval",
        "exec",
        "compile",
        "__import__",
    }
)
_UNACCOUNTED_CONTEXT = frozenset(
    {
        "job",
        "batch",
        "batch_payload",
        "workflow_manifest",
        "skill_versions",
        "root_dir",
        "material",
        "materials",
        "shared_resources",
        "report_auth_failure",
    }
)
_UNACCOUNTED_RUNTIME_KEYS = frozenset(
    {
        "job",
        "workspace",
        "job_batch",
        "skill_versions",
        "root_dir",
        "execution_id",
        "materials",
        "shared_resources",
    }
)


def code_side_effect_reason(code_text: str) -> str:
    """Conservative static gate for inputs outside the exact fingerprint.

    Opt-in remains the author's declaration that external service calls have no
    mutable business side effects. Constructs whose nondeterminism or hidden
    context is directly recognizable are rejected instead of being cached.
    """
    try:
        tree = ast.parse(code_text)
    except (SyntaxError, ValueError):
        return "code_unparseable"
    for item in ast.walk(tree):
        if isinstance(item, ast.Import):
            if any(
                alias.name.partition(".")[0] in _NON_DETERMINISTIC_IMPORTS for alias in item.names
            ):
                return "nondeterministic_import"
        elif isinstance(item, ast.ImportFrom):
            if (item.module or "").partition(".")[0] in _NON_DETERMINISTIC_IMPORTS:
                return "nondeterministic_import"
        elif isinstance(item, ast.Name) and item.id == "job" and isinstance(item.ctx, ast.Load):
            return "job_context"
        elif isinstance(item, ast.Attribute):
            if item.attr in _UNACCOUNTED_CONTEXT:
                return f"unaccounted_{item.attr}"
            if item.attr in _NON_DETERMINISTIC_CALLS:
                return f"nondeterministic_{item.attr}"
        elif isinstance(item, ast.Call) and isinstance(item.func, ast.Name):
            if item.func.id in _NON_DETERMINISTIC_CALLS:
                return f"nondeterministic_{item.func.id}"
        elif isinstance(item, ast.Subscript):
            slice_node = item.slice
            if (
                isinstance(slice_node, ast.Constant)
                and slice_node.value in _UNACCOUNTED_RUNTIME_KEYS
            ):
                return "unaccounted_runtime_context"
    return ""


def memo_support(
    node: Any,
    code_text: str,
    *,
    quality_replay: bool = False,
) -> MemoSupport:
    if not getattr(node, "memoize", False):
        return MemoSupport(False, "not_opted_in")
    if quality_replay:
        return MemoSupport(False, "quality_replay")
    if getattr(node, "node_type", "") != "code":
        return MemoSupport(False, "not_code")
    if getattr(node, "shard", None) is not None or getattr(node, "reduce", None) is not None:
        return MemoSupport(False, "sharded")
    if getattr(node, "material", False):
        return MemoSupport(False, "material")
    if getattr(node, "shared_resources", ()):
        return MemoSupport(False, "shared_resources")
    outputs = tuple(getattr(node, "outputs", ()) or ())
    if not outputs:
        return MemoSupport(False, "zero_outputs")
    try:
        inputs = set(declared_input_names(getattr(node, "inputs", ()) or ()))
        normalized_outputs = declared_input_names(outputs)
    except ValueError:
        return MemoSupport(False, "unsafe_artifact_name")
    if len(normalized_outputs) != len(outputs):
        return MemoSupport(False, "duplicate_output")
    if inputs.intersection(normalized_outputs):
        return MemoSupport(False, "read_modify_write")
    reason = code_side_effect_reason(code_text)
    if reason:
        return MemoSupport(False, reason)
    return MemoSupport(True)
