"""#1614 declaration, revision freezing, and inherit-diff semantics."""

from __future__ import annotations

import json
from dataclasses import asdict

import pytest
import yaml

from server.app.services.job_workflow_upgrade_diff import node_definition_hash
from server.app.workflows.definition import (
    workflow_definition_from_dict,
    workflow_definition_from_mapping,
)
from server.app.workflows.revision_echo import definition_to_yaml
from server.app.workflows.revision_format import (
    serialize_definition,
    workflow_definition_to_response_payload,
)
from server.app.workflows.schema import WorkflowDefinitionError

pytestmark = pytest.mark.no_db


def _raw() -> dict:
    return {
        "key": "ws-material-agent",
        "label": "Material Agent",
        "schema_version": 2,
        "nodes": {
            "start": {
                "type": "start",
                "accepted_item_types": ["material"],
            },
            "review": {
                "type": "agent",
                "execution": {
                    "runtime": "velites",
                    "provider": "stub",
                    "model": "stub",
                },
                "tools": ["read", "write"],
                "material": True,
                "inputs": ["upstream.json"],
                "outputs": ["answer.json"],
            },
        },
        "edges": [{"from": "start", "to": "review"}],
    }


def test_material_declaration_round_trips_yaml_snapshot_and_response() -> None:
    definition = workflow_definition_from_mapping(_raw())
    node = definition.nodes["review"]
    assert node.material is True

    echoed = yaml.safe_load(definition_to_yaml(definition))
    assert echoed["nodes"]["review"]["material"] is True
    assert workflow_definition_from_mapping(echoed).nodes["review"].material is True
    assert (
        workflow_definition_from_dict(json.loads(json.dumps(asdict(definition))))
        .nodes["review"]
        .material
        is True
    )

    serialized = serialize_definition(definition)
    assert '"material":true' in serialized
    payload = workflow_definition_to_response_payload(definition)
    review = next(item for item in payload["nodes"] if item["key"] == "review")
    assert review["inputs"] == ["upstream.json"], "input_artifacts semantics stay separate"
    assert "material" not in next(item for item in payload["nodes"] if item["key"] == "start")


def test_undeclared_and_explicit_false_have_the_same_legacy_serialization() -> None:
    undeclared = _raw()
    del undeclared["nodes"]["review"]["material"]
    explicit_false = _raw()
    explicit_false["nodes"]["review"]["material"] = False
    assert serialize_definition(
        workflow_definition_from_mapping(undeclared)
    ) == serialize_definition(workflow_definition_from_mapping(explicit_false))


@pytest.mark.parametrize("value", [None, "true", 1, [], {}])
def test_material_must_be_a_boolean(value: object) -> None:
    raw = _raw()
    raw["nodes"]["review"]["material"] = value
    with pytest.raises(WorkflowDefinitionError, match="material must be a boolean"):
        workflow_definition_from_mapping(raw)


def test_material_rejects_non_agent_and_non_velites_nodes() -> None:
    raw = _raw()
    raw["nodes"]["review"]["type"] = "code"
    with pytest.raises(WorkflowDefinitionError, match="only valid on an agent"):
        workflow_definition_from_mapping(raw)

    raw = _raw()
    raw["nodes"]["review"]["execution"]["runtime"] = "pi"
    with pytest.raises(WorkflowDefinitionError, match="requires execution.runtime: velites"):
        workflow_definition_from_mapping(raw)


def test_material_requires_a_direct_start_edge_and_material_contract() -> None:
    raw = _raw()
    raw["nodes"]["prepare"] = {"type": "code", "outputs": ["upstream.json"]}
    raw["edges"] = [
        {"from": "start", "to": "prepare"},
        {"from": "prepare", "to": "review"},
    ]
    with pytest.raises(WorkflowDefinitionError, match="requires a direct edge from start"):
        workflow_definition_from_mapping(raw)

    raw = _raw()
    raw["nodes"]["start"]["accepted_item_types"] = ["ref"]
    with pytest.raises(WorkflowDefinitionError, match="to accept material items"):
        workflow_definition_from_mapping(raw)


def test_inherit_hash_tracks_material_declaration_without_touching_input_artifacts() -> None:
    declared = workflow_definition_from_mapping(_raw()).nodes["review"]
    raw = _raw()
    del raw["nodes"]["review"]["material"]
    undeclared = workflow_definition_from_mapping(raw).nodes["review"]
    assert declared.inputs == undeclared.inputs
    assert node_definition_hash(declared) != node_definition_hash(undeclared)
    assert node_definition_hash(declared) == node_definition_hash(
        workflow_definition_from_dict(
            json.loads(json.dumps(asdict(workflow_definition_from_mapping(_raw()))))
        ).nodes["review"]
    )
