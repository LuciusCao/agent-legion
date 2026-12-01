from __future__ import annotations

import json

import pytest

from server.app.services.job_errors import InvalidOperationError
from server.app.services.run_expansion import (
    RUN_ITEMS_FORMAT,
    expansion_client_token,
    parse_run_items,
)
from server.app.services.run_item_resolution import resolve_run_items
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


def test_titles_are_display_metadata_with_generic_fallback() -> None:
    source = "workspace_workflow_abcdef123456"
    items = parse_run_items(
        _payload(
            [
                {"source_job_id": source, "title": "第 1 题 · 三角形 📐"},
                {"source_job_id": "source-b"},
                {"source_job_id": "source-c", "title": "题" * 200},
            ]
        ),
        3,
    )

    assert items[0]["title"] == "第 1 题 · 三角形 📐"
    assert items[1]["title"] == "source-b · item 2"
    assert items[2]["title"] == "题" * 200


def test_duplicate_titles_are_not_identity_and_planning_hash_covers_them() -> None:
    first = _payload([{"source_job_id": "source-a", "title": "重复标题"}])
    second = _payload([{"source_job_id": "source-a", "title": "另一个标题"}])
    assert first != second
    assert expansion_client_token("run-1", 0, "source-a") == expansion_client_token(
        "run-1", 0, "source-a"
    )
    items = parse_run_items(
        _payload(
            [
                {"source_job_id": "source-a", "title": "重复标题", "params": {"v": 1}},
                {"source_job_id": "source-b", "title": "重复标题", "params": {"v": 2}},
            ]
        ),
        2,
    )
    assert len(items) == 2
    with pytest.raises(InvalidOperationError, match="duplicates"):
        parse_run_items(
            _payload(
                [
                    {"source_job_id": "source-a", "title": "标题 A", "params": {"v": 1}},
                    {"source_job_id": "source-a", "title": "标题 B", "params": {"v": 1}},
                ]
            ),
            2,
        )


@pytest.mark.parametrize(
    "title",
    ["", "   ", "x" * 201, "line\nbreak", "nul\0", "next\u0085line", 123, None],
)
def test_invalid_titles_are_rejected(title) -> None:
    with pytest.raises(InvalidOperationError, match="title"):
        parse_run_items(_payload([{"source_job_id": "source-a", "title": title}]), 1)


class _BundleDb:
    def fetch_bundles_by_ids(self, workspace_id, ids):
        return {"bundle-1": {"name": "handoff~internal-name", "ready_count": 1, "file_count": 1}}

    def fetch_materials_by_ids(self, workspace_id, ids):
        return {}

    def external_connection_enabled_map(self, keys):
        return {}


def test_title_does_not_change_candidate_identity_and_plain_bundle_name_is_unchanged() -> None:
    ordinary = resolve_run_items(_BundleDb(), "ws", [{"type": "bundle", "bundle_id": "bundle-1"}])
    first = resolve_run_items(
        _BundleDb(),
        "ws",
        [{"type": "bundle", "bundle_id": "bundle-1", "client_token": "same", "title": "标题 A"}],
    )
    second = resolve_run_items(
        _BundleDb(),
        "ws",
        [{"type": "bundle", "bundle_id": "bundle-1", "client_token": "same", "title": "标题 B"}],
    )

    fallback = resolve_run_items(
        _BundleDb(),
        "ws",
        [
            {
                "type": "bundle",
                "bundle_id": "bundle-1",
                "client_token": "same",
                "source_job_id": "source-a",
            }
        ],
    )

    assert ordinary[0]["title"] == "handoff~internal-name"
    assert fallback[0]["title"] == "source-a · item 1"
    assert first[0]["title"] == "标题 A"
    assert second[0]["title"] == "标题 B"
    assert first[0]["entity_id"] == second[0]["entity_id"] == "bundle-1~same"
    assert first[0]["input"] == second[0]["input"] == {"type": "bundle", "bundle_id": "bundle-1"}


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


def test_start_declaration_rejects_approval_in_planning_ancestors() -> None:
    with pytest.raises(WorkflowDefinitionError, match="approval"):
        workflow_definition_from_dict(
            {
                "key": "ws",
                "label": "ws",
                "nodes": {
                    "start": {
                        "type": "start",
                        "run_expansion": {"node": "prepare", "artifact": "run_items.json"},
                    },
                    "preprocess": {"type": "code"},
                    "approval": {"type": "approval"},
                    "prepare": {"type": "code", "outputs": ["run_items.json"]},
                },
                "edges": [
                    {"source": "start", "target": "preprocess"},
                    {"source": "preprocess", "target": "approval"},
                    {"source": "approval", "target": "prepare"},
                ],
            }
        )


def test_start_declaration_allows_approval_after_planning() -> None:
    definition = workflow_definition_from_dict(
        {
            "key": "ws",
            "label": "ws",
            "nodes": {
                "start": {
                    "type": "start",
                    "run_expansion": {"node": "prepare", "artifact": "run_items.json"},
                },
                "prepare": {"type": "code", "outputs": ["run_items.json"]},
                "approval": {"type": "approval"},
                "consume": {"type": "code"},
            },
            "edges": [
                {"source": "start", "target": "prepare"},
                {"source": "prepare", "target": "approval"},
                {"source": "approval", "target": "consume"},
            ],
        }
    )

    assert definition.start_node.run_expansion.node == "prepare"
