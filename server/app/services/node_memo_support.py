"""Conservative static support matrix for exact memoized code nodes."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import Any

from server.app.services.node_memo_fingerprint import (
    declared_input_names,
    declared_names_in_order,
)
from server.app.services.node_memo_support_scope import SupportScan


@dataclass(frozen=True)
class MemoSupport:
    supported: bool
    reason: str = ""


def code_side_effect_reason(
    code_text: str,
    *,
    declared_inputs: tuple[str, ...] = (),
    expected_outputs: tuple[str, ...] = (),
    external_compute: bool = False,
    connection_key: str = "",
    connection_identity_complete: bool = False,
    invalid_public_fields: frozenset[str] = frozenset(),
) -> str:
    if invalid_public_fields:
        return "non_scalar_public_config"
    try:
        inputs = declared_names_in_order(declared_inputs)
        outputs = declared_names_in_order(expected_outputs)
        tree = ast.parse(code_text)
    except (SyntaxError, ValueError):
        return "code_unparseable"
    arguments = (inputs, outputs, external_compute, connection_key, connection_identity_complete)
    module = SupportScan(*arguments)
    reason, functions = module.module(tree)
    if reason:
        return reason
    for function in functions:
        scanner = SupportScan(
            *arguments,
            module_aliases=module.aliases,
            owners=module.owners,
            shadowed=module.shadowed,
            scope=f"{function.name}:{function.lineno}",
        )
        reason = scanner.function(function)
        if reason:
            return reason
    return ""


def memo_support(
    node: Any,
    code_text: str,
    *,
    quality_replay: bool = False,
    connection_key: str = "",
    connection_identity_complete: bool = False,
    invalid_public_fields: frozenset[str] = frozenset(),
) -> MemoSupport:
    if invalid_public_fields:
        return MemoSupport(False, "non_scalar_public_config")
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
    reason = code_side_effect_reason(
        code_text,
        declared_inputs=tuple(getattr(node, "inputs", ()) or ()),
        expected_outputs=outputs,
        external_compute=bool(getattr(node, "memoize_external_compute", False)),
        connection_key=connection_key,
        connection_identity_complete=connection_identity_complete,
        invalid_public_fields=invalid_public_fields,
    )
    return MemoSupport(False, reason) if reason else MemoSupport(True)
