from __future__ import annotations

import hashlib
import json

import pytest
import yaml

from server.app.services.node_execution_config import merge_reserved_execution_schema
from server.app.services.node_memo import (
    MemoConfigError,
    attach_node_memo_audit,
    build_effective_config_document,
    definite_miss_or_defer,
    frozen_node_memo_config,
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
TRUSTED_PROVENANCE = "versioned_resolver_v2"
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


def _trusted_document(config: dict, connection: dict | None = None) -> dict:
    return {
        "config": config,
        "connection": connection,
        "identity_provenance": TRUSTED_PROVENANCE,
    }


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


@pytest.mark.parametrize(
    "value",
    [float("inf"), -float("inf"), float("nan"), {"nested": [float("inf")]}, {"non-JSON"}],
)
def test_noncanonical_config_is_memo_error_and_cannot_be_fingerprinted(value) -> None:
    with pytest.raises(MemoConfigError, match="non_canonical_config"):
        build_effective_config_document(SCHEMA, {**_config(), "language": value}, _identity())
    with pytest.raises((TypeError, ValueError)):
        _fingerprint(effective_config=_trusted_document({"language": value}))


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


@pytest.mark.parametrize("plaintext", ["first", "second"])
def test_unknown_execution_visible_config_fails_closed_without_leaking(plaintext: str) -> None:
    with pytest.raises(MemoConfigError, match="unscoped_config") as caught:
        build_effective_config_document(SCHEMA, {"legacy_key": plaintext}, _identity())
    assert plaintext not in str(caught.value)


def test_secret_ref_without_schema_marker_still_binds_revision_to_fingerprint() -> None:
    config = {"language": {"secret_ref": "legacy-language"}}
    identity = _identity()
    identity["workspace_revisions"]["legacy-language"] = SECRET_REVISION
    first = build_effective_config_document(SCHEMA, config, identity)
    identity["workspace_revisions"]["legacy-language"] = OTHER_REVISION
    second = build_effective_config_document(SCHEMA, config, identity)

    assert first["config"]["language"] == {
        "secret_ref": "legacy-language",
        "revision": SECRET_REVISION,
    }
    assert second["config"]["language"]["revision"] == OTHER_REVISION
    assert _fingerprint(effective_config=first) != _fingerprint(effective_config=second)


@pytest.mark.parametrize(
    "document",
    [
        {"config": {"legacy": {"secret_ref": "shared"}}, "connection": None},
        {"config": {}, "connection": {"config": {"legacy": {"secret_ref": "shared"}}}},
        {
            "config": {"legacy": {"secret_ref": "shared", "revision": SECRET_REVISION}},
            "connection": None,
        },
    ],
)
def test_fingerprint_rejects_legacy_documents_without_trusted_provenance(document) -> None:
    with pytest.raises(ValueError, match="audit_identity_untrusted"):
        _fingerprint(effective_config=document)


@pytest.mark.parametrize(
    "revision",
    [None, "", "not-a-uuid", 17, True, [], {}, SECRET_REVISION.upper()],
)
def test_fingerprint_requires_canonical_uuid_in_trusted_projection(revision) -> None:
    document = _trusted_document({"legacy": {"secret_ref": "shared", "revision": revision}})
    with pytest.raises(ValueError, match="secret_revision_invalid"):
        _fingerprint(effective_config=document)


def test_fingerprint_rejects_connection_config_even_with_trusted_provenance() -> None:
    document = _trusted_document(
        {"connection_config": {"secret_ref": "shared", "revision": SECRET_REVISION}}
    )
    with pytest.raises(ValueError, match="unscoped_config"):
        _fingerprint(effective_config=document)


def test_fingerprint_allows_nested_literal_secret_ref_as_an_ordinary_public_value() -> None:
    document = _trusted_document({"payload": {"nested": {"secret_ref": "literal"}}})
    assert _fingerprint(effective_config=document).fingerprint_hash


def test_caller_connection_config_without_versioned_connection_fails_closed() -> None:
    identity = _identity()
    identity["workspace_revisions"]["caller-connection"] = SECRET_REVISION
    with pytest.raises(MemoConfigError, match="unscoped_config"):
        build_effective_config_document(
            SCHEMA,
            {"connection_config": {"secret_ref": "caller-connection"}},
            identity,
        )


def test_versioned_connection_overwrites_caller_block_after_identity_projection() -> None:
    identity = _identity()
    prepared = {
        "key": "cms",
        "type": "static_bearer",
        "enabled": True,
        "config": {"base_url": "https://service.invalid"},
    }
    identity["versioned_connection"] = prepared
    document = build_effective_config_document(
        SCHEMA,
        {**_config(), "connection_config": {"secret_ref": "caller-connection"}},
        identity,
    )

    assert document["identity_provenance"] == TRUSTED_PROVENANCE
    assert document["connection"] == prepared
    assert "connection_config" not in document["config"]


@pytest.mark.parametrize("revision", ["not-a-uuid", 17, None])
def test_frozen_v2_rejects_invalid_revision_shapes(revision) -> None:
    document = _trusted_document({"language": {"secret_ref": "legacy-token", "revision": revision}})
    snapshot = attach_node_memo_audit(
        "{}",
        {"version": 2, "supported": True, "reason": "", "effective_config": document},
    )

    supported, reason, _ = frozen_node_memo_config(snapshot)
    assert not supported and reason == "secret_revision_invalid"


def test_frozen_legacy_v1_rejects_even_random_canonical_uuid() -> None:
    document = {
        "config": {"language": {"secret_ref": "legacy-token", "revision": SECRET_REVISION}},
        "connection": None,
    }
    snapshot = attach_node_memo_audit(
        "{}",
        {"version": 1, "supported": True, "reason": "", "effective_config": document},
    )

    supported, reason, _ = frozen_node_memo_config(snapshot)
    assert not supported and reason == "audit_unsupported_version"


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
    assert code_side_effect_reason("def run(ctx):\n    return ctx.config['language']\n") == ""
    assert code_side_effect_reason("def run(ctx):\n    return ctx.config.get('language')\n") == ""
    assert (
        code_side_effect_reason("def run(ctx):\n    return runtime['node_config']['language']\n")
        == ""
    )
    assert (
        code_side_effect_reason(
            "def run(ctx):\n    return runtime.get('node_config').get('language')\n"
        )
        == ""
    )
    assert code_side_effect_reason("def run(ctx):\n    return runtime['capability']\n") == ""
    assert code_side_effect_reason("def run(ctx):\n    ctx.checkpoint()\n") == ""
    assert (
        code_side_effect_reason(
            "import json\n"
            "def run(ctx):\n"
            "    return ctx.artifacts.write_text('out.json', json.dumps({'input': 'x'}))\n",
            expected_outputs=("out.json",),
        )
        == ""
    )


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
        (
            "def run(ctx):\n    r: object = runtime\n    return r.get('job')['id']\n",
            "unaccounted_runtime_context",
            True,
        ),
        ("def run(ctx):\n    return (c := ctx).job_dir\n", "unsupported_binding", True),
        (
            "def run(ctx):\n    r, c = runtime, ctx\n    return r.get('job')['id']\n",
            "unsupported_binding",
            True,
        ),
        ("import os\ndef run(ctx):\n    return os.listdir('.')\n", "unsupported_call", True),
        ("import os\ndef run(ctx):\n    return os.uname()\n", "unsupported_call", True),
        (
            "import os\ndef run(ctx):\n    return os.symlink('input.json', 'out.json')\n",
            "unsupported_call",
            True,
        ),
        (
            "from pathlib import Path\ndef run(ctx):\n    return Path('.').glob('*')\n",
            "unsupported_call",
            True,
        ),
        (
            "def run(ctx):\n    ctx = runtime\n    return ctx.get('job')['id']\n",
            "unsupported_rebinding",
            True,
        ),
        ("def run(ctx):\n    return runtime.items()\n", "unaccounted_runtime_context", True),
        ("def run(ctx):\n    return runtime.copy()\n", "unaccounted_runtime_context", True),
        (
            "import os\ndef run(ctx: os.remove('input.json')):\n    return None\n",
            "unaccounted_file_io",
            True,
        ),
        (
            "def run(ctx):\n    return ctx.artifacts.write_json('out.json', runtime)\n",
            "unaccounted_runtime_context",
            True,
        ),
        ("def run(ctx):\n    return str(ctx)\n", "unsupported_call", True),
        (
            "import requests\n"
            "def run(ctx):\n"
            "    response = requests.get('https://compute.invalid')\n"
            "    return str(response)\n",
            "unsupported_call",
            True,
        ),
        ("import json\ndef run(ctx):\n    return str(json)\n", "unsupported_call", True),
        ("def run(ctx):\n    return unknown_name\n", "unsupported_name", True),
        (
            "def run(ctx):\n    return str(runtime.get('cancellation'))\n",
            "unsupported_call",
            True,
        ),
        ("def run(ctx):\n    return str(ctx.artifacts)\n", "unsupported_call", True),
        ("def run(ctx):\n    return str(ctx.logger)\n", "unsupported_call", True),
        ("def run(ctx):\n    return str(ctx.checkpoint)\n", "unsupported_call", True),
        (
            "def run(ctx):\n    return ctx.artifacts.write_json('out.json', ctx)\n",
            "unaccounted_context_value",
            True,
        ),
        (
            "def run(ctx):\n    return ctx.artifacts.write_json('out.json', runtime.get('cancellation'))\n",
            "unaccounted_runtime_context",
            True,
        ),
        ("def run(ctx):\n    return str(set(['a', 'b']))\n", "unsupported_call", True),
        ("def run(ctx):\n    return str(enumerate(['x']))\n", "unsupported_call", True),
        ("def run(ctx):\n    return '{}'.format(enumerate(['x']))\n", "unsupported_call", True),
        ("def run(ctx):\n    return '%s' % enumerate(['x'])\n", "unsupported_expression", True),
        ("def run(ctx):\n    return set(['x'])\n", "unsupported_call", True),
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


@pytest.mark.parametrize(
    "call",
    [
        "ctx.service_config('other')",
        "ctx.service_config(section='other')",
        "ctx.service_config(section=section)",
        "ctx.service_config()",
        "ctx.service_config('cms', legacy_keys=())",
        "ctx.service_config(section='cms', legacy_keys=())",
        "ctx.service_config(**{'section': 'cms'})",
    ],
)
def test_service_config_requires_exact_literal_section_signature(call: str) -> None:
    code = f"def run(ctx, section):\n    return {call}\n"
    assert (
        memo_support(_node(), code, connection_key="cms", connection_identity_complete=True).reason
        == "unaccounted_service_config"
    )


def test_service_config_keyword_and_annotated_assignment_are_supported() -> None:
    assert memo_support(
        _node(),
        "def run(ctx):\n    return ctx.service_config(section='cms')['base_url']\n",
        connection_key="cms",
        connection_identity_complete=True,
    ).supported
    assert memo_support(
        _node(memoize_external_compute=True),
        "import requests\n"
        "def run(ctx):\n"
        "    endpoint: str = 'https://compute.invalid'\n"
        "    return requests.post(endpoint, json={'input': 'x'})\n",
    ).supported


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (
            "import requests\n"
            "def run(ctx, url):\n"
            "    endpoint = 'https://compute.invalid'\n"
            "    endpoint = url\n"
            "    return requests.post(endpoint, json={'input': 'x'})\n",
            "unsupported_rebinding",
        ),
        (
            "import requests\n"
            "def run(ctx, payload):\n"
            "    body = {'input': 'x'}\n"
            "    body = payload\n"
            "    return requests.post('https://compute.invalid', json=body)\n",
            "unsupported_rebinding",
        ),
        (
            "import requests\n"
            "def run(ctx):\n"
            "    body = {'input': 'x'}\n"
            "    body = {'delete': True}\n"
            "    return requests.post('https://compute.invalid', json=body)\n",
            "unsupported_rebinding",
        ),
        (
            "import requests\n"
            "def helper():\n"
            "    endpoint = 'https://compute.invalid'\n"
            "    return endpoint\n"
            "def run(ctx):\n"
            "    endpoint = ctx.config['url']\n"
            "    return requests.post(endpoint, json={'input': 'x'})\n",
            "unsupported_cross_scope_binding",
        ),
        (
            "import requests\n"
            "def helper():\n"
            "    body = {'input': 'x'}\n"
            "    return body\n"
            "def run(ctx):\n"
            "    body = ctx.config['payload']\n"
            "    return requests.post('https://compute.invalid', json=body)\n",
            "unsupported_cross_scope_binding",
        ),
        (
            "import requests\n"
            "def helper():\n"
            "    endpoint = 'https://compute.invalid'\n"
            "def run(ctx):\n"
            "    return requests.post(endpoint, json={'input': 'x'})\n",
            "unproven_endpoint",
        ),
        (
            "import requests\n"
            "def run(ctx, ready):\n"
            "    if ready:\n"
            "        endpoint = 'https://compute.invalid'\n"
            "    return requests.post(endpoint, json={'input': 'x'})\n",
            "unsupported_control_flow",
        ),
        (
            "import requests\n"
            "def run(ctx, urls):\n"
            "    for endpoint in urls:\n"
            "        pass\n"
            "    return requests.post(endpoint, json={'input': 'x'})\n",
            "unsupported_statement",
        ),
    ],
)
def test_assignment_flow_and_function_scope_proofs_fail_closed(code: str, reason: str) -> None:
    assert memo_support(_node(memoize_external_compute=True), code).reason == reason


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
                "config_schema": {
                    "type": "object",
                    "properties": {"api_token": {"type": "string", "secret": True}},
                },
                "config": {"api_token": {"secret_ref": "node:wf:step:api_token"}},
            },
        },
        "edges": [{"from": "_start", "to": "step"}],
    }
    definition = workflow_definition_from_mapping(raw)
    echoed = yaml.safe_load(definition_to_yaml(definition))
    assert echoed["nodes"]["step"]["memoize"] is True
    assert echoed["nodes"]["step"]["memoize_external_compute"] is True
    assert echoed["nodes"]["step"]["config_schema"] == raw["nodes"]["step"]["config_schema"]
    assert echoed["nodes"]["step"]["config"] == raw["nodes"]["step"]["config"]
    reparsed = workflow_definition_from_mapping(echoed).nodes["step"]
    assert reparsed.memoize is True
    assert reparsed.config_schema == raw["nodes"]["step"]["config_schema"]
    assert reparsed.config == raw["nodes"]["step"]["config"]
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
