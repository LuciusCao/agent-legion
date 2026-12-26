from __future__ import annotations

import hashlib
import json

import pytest
import yaml

from server.app.services.node_execution_config import merge_reserved_execution_schema
from server.app.services.node_memo import (
    MemoConfigError,
    build_effective_config_document,
    definite_miss_or_defer,
)
from server.app.services.node_memo_fingerprint import (
    build_fingerprint,
    canonical_json,
    code_side_effect_reason,
    memo_support,
    normalize_input_refs,
    stage_local_input_refs,
)
from server.app.workflows.definition import (
    WorkflowDefinitionError,
    workflow_definition_from_mapping,
)
from server.app.workflows.revision_echo import definition_to_yaml
from server.app.workflows.revision_format import serialize_definition
from server.app.workflows.schema import WorkflowNode, WorkflowReduceSpec, WorkflowShardSpec

pytestmark = pytest.mark.no_db

SECRET_REVISION = "0f7b79f0-8a2c-4a0f-9e20-3c234e2ac14a"
OTHER_REVISION = "8e4ba70f-c6fc-4eb4-a26a-e44c94f0704b"
CODE = "def run(ctx):\n    return None\n"
CODE_HASH = hashlib.sha256(CODE.encode()).hexdigest()
SCHEMA = merge_reserved_execution_schema(
    {
        "type": "object",
        "properties": {
            "language": {"type": "string", "default": "zh"},
            "temperature": {"type": "number", "default": 1.0, "runtime_mutable": True},
            "api_token": {"type": "string", "secret": True},
            "connection": {"type": "string", "default": "cms"},
        },
    }
)


def _identity() -> dict:
    return {
        "workspace_revisions": {"node:wf:step:api_token": SECRET_REVISION},
        "instance_revisions": {"conn:cms:token": OTHER_REVISION},
        "connection": {
            "type": "static_bearer",
            "enabled": 1,
            "config_json": json.dumps(
                {
                    "base_url": "https://service.invalid",
                    "token": {"secret_ref": "conn:cms:token"},
                }
            ),
        },
    }


def _config() -> dict:
    return {
        "language": "zh",
        "temperature": 1.0,
        "timeout_seconds": 600,
        "sandbox_network": True,
        "api_token": {"secret_ref": "node:wf:step:api_token"},
        "connection": "cms",
    }


def _document() -> dict:
    return build_effective_config_document(SCHEMA, _config(), _identity())


def _fingerprint(**changes):
    values = {
        "workspace_id": "ws-a",
        "node_key": "step",
        "code_hash": CODE_HASH,
        "input_refs": {"./b.json": "sha256:" + "2" * 64, "a.json": "sha256:" + "1" * 64},
        "effective_config": _document(),
    }
    values.update(changes)
    return build_fingerprint(**values)


def test_canonical_json_sorts_objects_preserves_arrays_and_rejects_nonfinite() -> None:
    assert canonical_json({"b": [2, 1], "a": None}) == '{"a":null,"b":[2,1]}'
    assert canonical_json({"b": [2, 1], "a": None}) == canonical_json({"a": None, "b": [2, 1]})
    assert canonical_json([1, 2]) != canonical_json([2, 1])
    assert canonical_json({"x": 1}) != canonical_json({"x": 1.0})
    assert canonical_json({"x": None}) != canonical_json({})
    for value in (float("nan"), float("inf"), -float("inf")):
        with pytest.raises(ValueError):
            canonical_json(value)


def test_fingerprint_is_stable_and_every_semantic_component_changes_it() -> None:
    baseline = _fingerprint()
    assert baseline == _fingerprint(
        input_refs=(("a.json", "sha256:" + "1" * 64), ("b.json", "sha256:" + "2" * 64))
    )
    variants = (
        _fingerprint(workspace_id="ws-b"),
        _fingerprint(node_key="other"),
        _fingerprint(code_hash="0" * 64),
        _fingerprint(input_refs={"a.json": "sha256:" + "1" * 64}),
        _fingerprint(effective_config={**_document(), "config": {"language": "en"}}),
    )
    assert len({item.fingerprint_hash for item in (baseline, *variants)}) == 1 + len(variants)
    assert normalize_input_refs({"./a.json": "sha256:" + "1" * 64}) == (
        {"name": "a.json", "sha256": "1" * 64},
    )


def test_effective_config_ignores_only_timeout_and_freezes_secret_revisions() -> None:
    document = _document()
    assert "timeout_seconds" not in document["config"]
    assert document["config"]["temperature"] == 1.0
    assert document["config"]["sandbox_network"] is True
    assert document["config"]["api_token"] == {
        "secret_ref": "node:wf:step:api_token",
        "revision": SECRET_REVISION,
    }
    assert document["connection"]["config"]["token"]["revision"] == OTHER_REVISION
    assert document == build_effective_config_document(
        SCHEMA, {**_config(), "timeout_seconds": 1}, _identity()
    )
    assert document != build_effective_config_document(
        SCHEMA, {**_config(), "temperature": 0.5}, _identity()
    )
    changed = _identity()
    changed["workspace_revisions"] = {"node:wf:step:api_token": OTHER_REVISION}
    changed_document = build_effective_config_document(SCHEMA, _config(), changed)
    assert changed_document != document
    serialized = canonical_json(document)
    assert "plaintext" not in serialized and "ciphertext" not in serialized


def test_secret_plaintext_and_missing_revision_fail_closed_without_leaking() -> None:
    with pytest.raises(MemoConfigError, match="secret_plaintext") as caught:
        build_effective_config_document(
            SCHEMA, {**_config(), "api_token": "do-not-leak"}, _identity()
        )
    assert "do-not-leak" not in str(caught.value)
    identity = _identity()
    identity["workspace_revisions"] = {}
    with pytest.raises(MemoConfigError, match="secret_revision_missing"):
        build_effective_config_document(SCHEMA, _config(), identity)


def _node(**changes) -> WorkflowNode:
    values = {
        "key": "step",
        "label": "Step",
        "capability": "",
        "memoize": True,
        "outputs": ["out.json"],
    }
    values.update(changes)
    return WorkflowNode(**values)


@pytest.mark.parametrize(
    ("node", "code", "replay", "reason"),
    [
        (_node(), CODE, True, "quality_replay"),
        (_node(node_type="agent"), CODE, False, "not_code"),
        (_node(shard=WorkflowShardSpec(count=2)), CODE, False, "sharded"),
        (_node(reduce=WorkflowReduceSpec(from_node="other")), CODE, False, "sharded"),
        (_node(material=True), CODE, False, "material"),
        (_node(shared_resources=("resource",)), CODE, False, "shared_resources"),
        (_node(outputs=[]), CODE, False, "zero_outputs"),
        (_node(inputs=["out.json"]), CODE, False, "read_modify_write"),
        (_node(), "import random\n" + CODE, False, "nondeterministic_import"),
        (_node(), "import time\n" + CODE, False, "nondeterministic_import"),
        (_node(), "def run(ctx):\n    return ctx.material\n", False, "unaccounted_material"),
        (_node(), "def run(ctx):\n    return ctx.batch\n", False, "unaccounted_batch"),
        (
            _node(),
            "def run(ctx):\n    return ctx.report_auth_failure()\n",
            False,
            "unaccounted_report_auth_failure",
        ),
    ],
)
def test_unsupported_shapes_fail_closed(node, code, replay, reason) -> None:
    assert memo_support(node, code, quality_replay=replay).reason == reason


def test_pure_opted_in_code_is_supported() -> None:
    assert memo_support(_node(), CODE).supported
    assert code_side_effect_reason("def run(ctx):\n    return ctx.config\n") == ""


def test_memoize_declaration_round_trips_and_default_does_not_change_snapshot() -> None:
    raw = {
        "key": "wf",
        "label": "Workflow",
        "nodes": {
            "_start": {"type": "start"},
            "step": {"type": "code", "memoize": True, "outputs": ["out.json"]},
        },
        "edges": [{"from": "_start", "to": "step"}],
    }
    definition = workflow_definition_from_mapping(raw)
    echoed = yaml.safe_load(definition_to_yaml(definition))
    assert echoed["nodes"]["step"]["memoize"] is True
    assert workflow_definition_from_mapping(echoed).nodes["step"].memoize is True
    assert '"memoize":true' in serialize_definition(definition)
    raw["nodes"]["step"].pop("memoize")
    plain = workflow_definition_from_mapping(raw)
    assert "memoize" not in json.loads(serialize_definition(plain))["nodes"]["step"]
    raw["nodes"]["step"]["memoize"] = "yes"
    with pytest.raises(WorkflowDefinitionError, match="memoize must be a boolean"):
        workflow_definition_from_mapping(raw)


def test_local_input_freeze_uses_normalized_uncompressed_hashes(tmp_path) -> None:
    (tmp_path / "a.json").write_bytes(b"first")
    refs = stage_local_input_refs(tmp_path, ("./a.json", "a.json"))
    assert refs == (("a.json", "sha256:" + hashlib.sha256(b"first").hexdigest()),)
    frozen = _fingerprint(input_refs=refs)
    (tmp_path / "a.json").write_bytes(b"second")
    assert _fingerprint(input_refs=refs) == frozen
    assert _fingerprint(input_refs=stage_local_input_refs(tmp_path, ("a.json",))) != frozen


class _LookupDb:
    def __init__(self, rows=(), error=None) -> None:
        self.rows = list(rows)
        self.error = error

    def list_active_node_memo_entries(self, *args, **kwargs):
        if self.error is not None:
            raise self.error
        return self.rows


def test_lookup_distinguishes_definite_miss_defer_and_nonempty() -> None:
    miss = definite_miss_or_defer(_LookupDb(), _fingerprint())
    assert miss.kind == "miss"
    assert miss.metadata["event"] == "memo_cache_miss"
    assert miss.metadata["fingerprint_hash"] == _fingerprint().fingerprint_hash
    defer = definite_miss_or_defer(_LookupDb(error=TimeoutError()), _fingerprint())
    assert defer.kind == "defer"
    assert defer.metadata["event"] == "memo_cache_defer"
    assert (
        definite_miss_or_defer(_LookupDb(rows=[{"id": "entry"}]), _fingerprint()).kind == "not_miss"
    )
