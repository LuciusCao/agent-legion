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
    normalize_input_refs,
)
from server.app.services.node_memo_support import code_side_effect_reason, memo_support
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
        "declared_inputs": ("b.json", "a.json"),
        "expected_outputs": ("out.json",),
        "capability": "",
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
        _fingerprint(declared_inputs=("a.json", "b.json")),
        _fingerprint(expected_outputs=("new.json",)),
        _fingerprint(capability="other"),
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


@pytest.mark.parametrize(
    ("code", "reason", "external"),
    [
        (
            "def run(ctx):\n    return ctx.artifacts.read_json_object('undeclared.json')\n",
            "undeclared_artifact_read",
            True,
        ),
        (
            "def run(ctx):\n    return runtime.get('job')['id']\n",
            "unaccounted_runtime_context",
            True,
        ),
        ("def run(ctx):\n    return ctx.job_dir\n", "unaccounted_job_dir", True),
        (
            "from os import urandom as opaque\ndef run(ctx):\n    return opaque(8)\n",
            "nondeterministic_urandom",
            True,
        ),
        (
            "import requests\ndef run(ctx):\n    return requests.post('https://compute.invalid')\n",
            "external_side_effect",
            False,
        ),
        (
            "import requests\ndef run(ctx):\n    return requests.put('https://compute.invalid')\n",
            "external_mutation",
            True,
        ),
        ("def run(ctx):\n    return open('other.json').read()\n", "unaccounted_file_io", True),
        (
            "def run(ctx):\n    r = runtime\n    return r.get('job')['id']\n",
            "unaccounted_runtime_context",
            True,
        ),
        ("def run(ctx):\n    c = ctx\n    return c.job_dir\n", "unaccounted_job_dir", True),
        (
            "def run(ctx):\n    reader = getattr(ctx.artifacts, 'read_text')\n    return reader('undeclared.txt')\n",
            "undeclared_artifact_read",
            True,
        ),
        (
            "def run(ctx):\n    return getattr(ctx.artifacts, 'read_text')('undeclared.txt')\n",
            "dynamic_context",
            True,
        ),
        (
            "import os\ndef run(ctx):\n    return os.remove('undeclared.txt')\n",
            "unaccounted_file_io",
            True,
        ),
        ("import os\ndef run(ctx):\n    return os.getpid()\n", "nondeterministic_getpid", True),
        ("def run(ctx):\n    return hash('stable?')\n", "nondeterministic_hash", True),
        (
            "def run(ctx):\n    return ctx.service_config('cms')\n",
            "unaccounted_service_config",
            True,
        ),
        (
            "import requests\ndef run(ctx, url):\n    return requests.post(url, json={'delete': True})\n",
            "unproven_endpoint",
            True,
        ),
        (
            "import requests\ndef run(ctx):\n    return requests.post('https://compute.invalid', json={'delete': True})\n",
            "non_idempotent_effect",
            True,
        ),
        (
            "import requests\ndef run(ctx):\n    return requests.post('https://compute.invalid')\n",
            "unproven_payload",
            True,
        ),
        (
            "import requests\ndef run(ctx, payload):\n    return requests.post('https://compute.invalid', json=payload)\n",
            "unproven_payload",
            True,
        ),
        (
            "import urllib.request\ndef run(ctx, url):\n    return urllib.request.urlopen(url)\n",
            "unsupported_urlopen",
            True,
        ),
    ],
)
def test_unaccounted_context_and_side_effects_fail_closed(code, reason, external) -> None:
    assert (
        code_side_effect_reason(
            code,
            declared_inputs=("input.json",),
            expected_outputs=("out.json",),
            external_compute=external,
        )
        == reason
    )
    assert memo_support(_node(memoize_external_compute=external), code).reason == reason


def test_declared_artifacts_and_external_idempotent_compute_are_supported() -> None:
    node = _node(inputs=["input.json"], memoize_external_compute=True)
    code = (
        "import requests\n"
        "def run(ctx):\n"
        "    value = ctx.artifacts.read_json_object('input.json')\n"
        "    response = requests.post('https://compute.invalid', json=value)\n"
        "    ctx.artifacts.write_json('out.json', response.json())\n"
        "    return runtime.get('capability', '')\n"
    )
    assert memo_support(node, code).supported


def test_service_config_and_external_compute_require_complete_identity() -> None:
    node = _node(inputs=["input.json"], memoize_external_compute=True)
    code = (
        "import requests\n"
        "def run(ctx):\n"
        "    endpoint = ctx.service_config('cms')['base_url']\n"
        "    payload = ctx.artifacts.read_json_object('input.json')\n"
        "    return requests.post(endpoint, json=payload)\n"
    )
    assert memo_support(
        node,
        code,
        connection_key="cms",
        connection_identity_complete=True,
    ).supported
    assert memo_support(node, code).reason == "unaccounted_service_config"
    assert (
        memo_support(
            node,
            code,
            connection_key="other",
            connection_identity_complete=True,
        ).reason
        == "unaccounted_service_config"
    )


def test_declared_artifact_paths_allow_only_statically_proven_names() -> None:
    node = _node(inputs=["input.json"])
    assert memo_support(
        node,
        "def run(ctx):\n    return ctx.artifacts.path('input.json').read_text()\n",
    ).supported
    assert memo_support(
        node,
        "def run(ctx):\n    return ctx.artifacts.path(runtime['expected_outputs'][0]).write_text('{}')\n",
    ).supported
    assert (
        memo_support(node, "def run(ctx):\n    return ctx.artifacts.path('other.json')\n").reason
        == "unproven_artifact_name"
    )


def test_memoize_declaration_round_trips_and_default_does_not_change_snapshot() -> None:
    raw = {
        "key": "wf",
        "label": "Workflow",
        "nodes": {
            "_start": {"type": "start"},
            "step": {
                "type": "code",
                "memoize": True,
                "memoize_external_compute": True,
                "outputs": ["out.json"],
            },
        },
        "edges": [{"from": "_start", "to": "step"}],
    }
    definition = workflow_definition_from_mapping(raw)
    echoed = yaml.safe_load(definition_to_yaml(definition))
    assert echoed["nodes"]["step"]["memoize"] is True
    assert echoed["nodes"]["step"]["memoize_external_compute"] is True
    assert workflow_definition_from_mapping(echoed).nodes["step"].memoize is True
    assert '"memoize":true' in serialize_definition(definition)
    assert '"memoize_external_compute":true' in serialize_definition(definition)
    raw["nodes"]["step"].pop("memoize")
    raw["nodes"]["step"].pop("memoize_external_compute")
    plain = workflow_definition_from_mapping(raw)
    assert "memoize" not in json.loads(serialize_definition(plain))["nodes"]["step"]
    assert (
        "memoize_external_compute" not in json.loads(serialize_definition(plain))["nodes"]["step"]
    )
    raw["nodes"]["step"]["memoize"] = "yes"
    with pytest.raises(WorkflowDefinitionError, match="memoize must be a boolean"):
        workflow_definition_from_mapping(raw)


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
