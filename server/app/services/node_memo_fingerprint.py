"""Versioned exact fingerprints and fail-closed support rules for code memoization.

The payload never contains secret values. Secret-bearing fields and connection
credentials are represented only by their vault reference and random revision.
Canonical JSON sorts object keys, preserves array order, rejects non-finite
numbers, and distinguishes nulls, booleans, integers, and floats. Input/output
declarations retain their code-visible order and join capability in the hash.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from server.app.workflows.validation_view import safe_relative

FINGERPRINT_VERSION = 2
MEMO_AUDIT_KEY = "_node_memo"
MEMO_AUDIT_VERSION = 2
MEMO_CONFIG_PROVENANCE = "versioned_resolver_v2"
_HASH = re.compile(r"[0-9a-f]{64}")
_REF = re.compile(r"sha256:([0-9a-f]{64})")
_REVISION = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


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


def manifest_input_refs(manifest: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    refs = manifest.get("input_artifacts") or {}
    if not isinstance(refs, Mapping):
        return ()
    return tuple(sorted((str(name), str(ref)) for name, ref in refs.items()))


def declared_names_in_order(inputs: Iterable[str]) -> tuple[str, ...]:
    """Normalized declarations in the exact order exposed to node code."""
    names: list[str] = []
    for raw_name in inputs:
        name = safe_relative(str(raw_name))
        if name is None:
            raise ValueError("memo declarations contain an unsafe artifact name")
        names.append(name)
    return tuple(names)


def validate_config_secret_revisions(document: Mapping[str, Any]) -> None:
    """Require the fixed resolver's provenance and canonical secret identities."""
    if document.get("identity_provenance") != MEMO_CONFIG_PROVENANCE:
        raise ValueError("audit_identity_untrusted")
    config = document.get("config")
    if isinstance(config, Mapping) and "connection_config" in config:
        raise ValueError("unscoped_config")
    connection = document.get("connection")
    containers = [config, connection.get("config") if isinstance(connection, Mapping) else None]
    for container in containers:
        if not isinstance(container, Mapping):
            continue
        for value in container.values():
            if not isinstance(value, Mapping) or "secret_ref" not in value:
                continue
            if "revision" not in value:
                raise ValueError("secret_revision_missing")
            if (
                set(value) != {"secret_ref", "revision"}
                or not isinstance(value["revision"], str)
                or _REVISION.fullmatch(value["revision"]) is None
            ):
                raise ValueError("secret_revision_invalid")


def build_fingerprint(
    *,
    workspace_id: str,
    node_key: str,
    code_hash: str,
    input_refs: Mapping[str, Any] | Iterable[tuple[str, Any]],
    effective_config: Mapping[str, Any],
    declared_inputs: Iterable[str],
    expected_outputs: Iterable[str],
    capability: str,
) -> NodeMemoFingerprint:
    if not workspace_id or not node_key:
        raise ValueError("memo fingerprints require workspace and node identities")
    validate_config_secret_revisions(effective_config)
    normalized_inputs = normalize_input_refs(input_refs)
    input_declarations = declared_names_in_order(declared_inputs)
    output_declarations = declared_names_in_order(expected_outputs)
    input_hash = _json_hash(
        {
            "declared_inputs": list(input_declarations),
            "refs": list(normalized_inputs),
            "expected_outputs": list(output_declarations),
        }
    )
    effective_config_hash = _json_hash(dict(effective_config))
    validated_code_hash = _valid_hash(code_hash)
    identity = {
        "fingerprint_version": FINGERPRINT_VERSION,
        "workspace_id": workspace_id,
        "node_key": node_key,
        "capability": capability,
        "code_hash": validated_code_hash,
        "input_hash": input_hash,
        "input_declarations": list(input_declarations),
        "expected_outputs": list(output_declarations),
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
