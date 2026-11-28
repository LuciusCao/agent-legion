from __future__ import annotations

import json

import pytest

from server.app.services.job_errors import InvalidOperationError
from server.app.services.run_expansion import (
    RUN_ITEMS_FORMAT,
    expansion_client_token,
    parse_run_items,
)
from server.app.workflows.definition import workflow_definition_from_dict
from server.app.workflows.revision_format import serialize_definition
from server.app.workflows.schema import WorkflowDefinitionError

pytestmark = pytest.mark.no_db


def _payload(items, *, format: str = RUN_ITEMS_FORMAT) -> bytes:
    return json.dumps({"format": format, "items": items}).encode("utf-8")


def test_descriptors_preserve_params_and_opaque_deterministic_tokens() -> None:
    items = parse_run_items(
        _payload(
            [
                {"source_job_id": "source-a"},
                {"source_job_id": "source-a", "params": {"业务": {"variant": "蓝色"}}},
                {"source_job_id": "source-b", "params": {"variant": "plain"}},
            ]
        ),
        3,
    )

    assert "params" not in items[0]
    assert items[1]["params"] == {"业务": {"variant": "蓝色"}}
    first = expansion_client_token("run-1", 1, "source-a")
    assert first == expansion_client_token("run-1", 1, "source-a")
    assert first != expansion_client_token("run-1", 2, "source-a")
    assert "蓝色" not in first and "source-a" not in first and "业务" not in first


@pytest.mark.parametrize(
    "payload",
    [
        b"not-json",
        _payload([]),
        _payload([{"source_job_id": "a"}, {"source_job_id": "a"}], format="wrong"),
        _payload([{"source_job_id": "a", "material_id": "forbidden"}]),
        _payload([{"source_job_id": "a"}, {"source_job_id": "a", "params": {}}]),
        _payload([{"source_job_id": "a", "params": {"nested": {"secret_ref": "vault"}}}]),
        _payload([{"source_job_id": "a", "params": {"bad": float("nan")}}]),
        b'{"format":"agent-legion-run-items-v1","items":[],"items":[]}',
    ],
)
def test_malformed_zero_duplicate_and_secret_descriptors_fail_closed(payload: bytes) -> None:
    with pytest.raises(InvalidOperationError):
        parse_run_items(payload, 10)


def test_too_many_items_are_rejected_before_job_creation() -> None:
    with pytest.raises(InvalidOperationError, match="too many"):
        parse_run_items(_payload([{"source_job_id": "a", "params": {"i": 1}}] * 3), 2)


def _definition(run_expansion=None):
    start = {"type": "start"}
    if run_expansion is not None:
        start["run_expansion"] = run_expansion
    return workflow_definition_from_dict(
        {
            "key": "ws",
            "label": "ws",
            "nodes": {
                "start": start,
                "prepare": {"type": "code", "outputs": ["run_items.json"]},
            },
            "edges": [{"source": "start", "target": "prepare"}],
        }
    )


def test_start_declaration_round_trips_without_changing_legacy_snapshots() -> None:
    definition = _definition({"node": "prepare", "artifact": "run_items.json"})
    serialized = serialize_definition(definition)
    restored = workflow_definition_from_dict(json.loads(serialized))
    assert restored.start_node.run_expansion.node == "prepare"
    assert restored.start_node.run_expansion.artifact == "run_items.json"

    legacy = serialize_definition(_definition())
    assert "run_expansion" not in legacy


@pytest.mark.parametrize(
    "declaration",
    [
        {"node": "missing", "artifact": "run_items.json"},
        {"node": "prepare", "artifact": "other.json"},
        {"node": "prepare"},
        {"node": "prepare", "artifact": "run_items.json", "extra": True},
    ],
)
def test_start_declaration_requires_exact_executable_output(declaration) -> None:
    with pytest.raises(WorkflowDefinitionError):
        _definition(declaration)
