from __future__ import annotations

from dataclasses import asdict
from typing import Any, cast

import yaml

from server.app.workflows.definition import WorkflowDefinition
from server.app.workflows.schema import WorkflowNode
from server.app.workflows.start_text_input import text_input_payload
from server.app.workflows.workflow_node_skill import apply_skill_echo


def apply_shard_echo(raw_node: dict[str, Any], node: WorkflowNode) -> None:
    """Echo the fan-out declaration; omitted when unset. Only non-default
    keys are written (the loader re-applies max_shards 1000 and the None
    optionals), so the echo re-parses to an equal spec (#458).
    """
    if node.shard is None:
        return
    shard: dict[str, Any] = {}
    if node.shard.over is not None:
        shard["over"] = node.shard.over
    if node.shard.count is not None:
        shard["count"] = node.shard.count
    if node.shard.max_concurrency is not None:
        shard["max_concurrency"] = node.shard.max_concurrency
    if node.shard.max_shards != 1000:
        shard["max_shards"] = node.shard.max_shards
    raw_node["shard"] = shard


def definition_to_yaml(definition: WorkflowDefinition) -> str:
    payload: dict[str, Any] = {
        "key": definition.key,
        "label": definition.label,
        "schema_version": 2,
        "intake": {
            "modes": {
                key: {
                    "label": mode.label,
                    "input_field": mode.input_field,
                }
                for key, mode in definition.intake.modes.items()
            }
        },
    }
    payload["nodes"] = {}
    payload["edges"] = []
    for key, node in definition.nodes.items():
        raw_node: dict[str, Any] = {"label": node.label}
        # The explicit type must round-trip — dropping it would normalize an
        # Agent node back to code on the next load. start/approval declare no
        # capability; code keeps the string field even when its optional label
        # is empty; start carries the entry contract instead (D1).
        raw_node["type"] = node.node_type
        if node.node_type == "start":
            raw_node["accepted_item_types"] = list(node.accepted_item_types)
            if node.run_expansion is not None:
                raw_node["run_expansion"] = asdict(node.run_expansion)
            if node.text_input is not None and (
                node.text_input.label or node.text_input.filename or node.text_input.template
            ):
                raw_node["text_input"] = text_input_payload(node.text_input)
        if node.node_type not in ("start", "approval"):
            raw_node["capability"] = node.capability
        raw_node["after"] = node.after
        raw_node["inputs"] = node.inputs
        raw_node["outputs"] = node.outputs
        if node.memoize:
            raw_node["memoize"] = True
        if node.memoize_external_compute:
            raw_node["memoize_external_compute"] = True
        if node.terminal is not None:
            raw_node["terminal"] = {"outcome": node.terminal.outcome}
        # #458: the fan-out/fan-in declarations must echo or the studio's
        # initial YAML (built from the active revision) shows a ghost change
        # against its own baseline — and publishing that echo would silently
        # drop them.
        apply_shard_echo(raw_node, node)
        if node.reduce is not None:
            raw_node["reduce"] = {"from": node.reduce.from_node}
        # Legacy defaults are materialized before this point; echo the complete
        # effective node profile so mapping re-loading preserves it without a
        # top-level block.
        execution = {key: value for key, value in asdict(node.execution).items() if value}
        if execution:
            raw_node["execution"] = execution
        if node.config:
            raw_node["config"] = node.config
        if node.config_schema:
            raw_node["config_schema"] = node.config_schema
        if node.tools:
            raw_node["tools"] = list(node.tools)
        if node.material:
            raw_node["material"] = True
        if node.shared_resources:
            raw_node["shared_resources"] = list(node.shared_resources)
        # #933: self-contained agent profile labels (runtime echoes with
        # the execution block above).
        if node.requires_labels:
            raw_node["requires_labels"] = dict(node.requires_labels)
        if node.on_failure:
            raw_node["on_failure"] = dict(node.on_failure)
        if node.failure_default:
            raw_node["failure_default"] = node.failure_default
        apply_skill_echo(raw_node, node)
        payload["nodes"][key] = raw_node
    for edge in definition.edges:
        raw_edge: dict[str, Any] = {"from": edge.source, "to": edge.target}
        if edge.condition is not None:
            raw_edge["when"] = asdict(edge.condition)
        payload["edges"].append(raw_edge)
    return cast(str, yaml.safe_dump(payload, allow_unicode=True, sort_keys=False))
