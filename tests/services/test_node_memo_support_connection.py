from __future__ import annotations

import pytest

from server.app.services.node_memo_support import memo_support
from server.app.workflows.schema import WorkflowNode

pytestmark = pytest.mark.no_db


def _node(inputs: tuple[str, ...] = ()) -> WorkflowNode:
    return WorkflowNode(
        key="step",
        label="Step",
        capability="",
        memoize=True,
        memoize_external_compute=True,
        inputs=list(inputs),
        outputs=["out.json"],
    )


@pytest.mark.parametrize(
    "expression",
    [
        "ctx.config['connection_config']['token']",
        "ctx.config.get('connection_config')['token']",
        "ctx.config['connection_config'].get('token')",
        "ctx.config.get('connection_config').get('token')",
        "runtime['node_config']['connection_config']['token']",
        "runtime.get('node_config')['connection_config']['token']",
        "runtime['node_config'].get('connection_config')['token']",
        "runtime.get('node_config').get('connection_config')['token']",
        "ctx.service_config('cms')['token']",
        "ctx.service_config('cms').get('token')",
        "ctx.config['connection_config']['session_id']",
        "ctx.config['connection_config']['secret']",
        "ctx.config['connection_config']['unknown']",
        "ctx.config['connection_config'][key]",
        "ctx.config['connection_config']",
        "runtime['node_config']['connection_config']",
        "list(ctx.config['connection_config'].items())",
        "dict(ctx.config['connection_config'])",
        "json.dumps(ctx.config['connection_config'])",
        "ctx.config['api_token']",
        "ctx.config['connection_config']['client_params']",
        "ctx.config['connection_config']['nonce']",
        "ctx.config['connection_config']['client_params']['token']",
        "ctx.service_config('cms')['client_params']['token']",
        "list(ctx.config['connection_config']['client_params'].items())",
        "dict(ctx.config['connection_config']['client_params'])",
        "json.dumps(ctx.config['connection_config']['client_params'])",
        "ctx.config['connection_config']['base_url']['nested']",
        "ctx.service_config('cms')['base_url']['nested']",
        "ctx.service_config('cms').get('base_url')[key]",
        "json.dumps(ctx.service_config('cms')['base_url'])",
        "dict(ctx.service_config('cms')['base_url'])",
        "list(ctx.service_config('cms')['base_url'].items())",
    ],
)
def test_acquired_or_unknown_connection_material_fails_closed(expression: str) -> None:
    code = f"import json\ndef run(ctx, key):\n    return {expression}\n"
    assert (
        memo_support(_node(), code, connection_key="cms", connection_identity_complete=True).reason
        == "unaccounted_connection_material"
    )


def test_connection_mapping_aliases_and_expansion_fail_closed() -> None:
    code = (
        "def run(ctx):\n"
        "    connection = ctx.config['connection_config']\n"
        "    return connection['base_url']\n"
    )
    assert (
        memo_support(_node(), code, connection_key="cms", connection_identity_complete=True).reason
        == "unaccounted_connection_material"
    )


@pytest.mark.parametrize(
    "expression",
    [
        "getattr(ctx.config['connection_config'], 'token')",
        "getattr(ctx, 'service_config')('cms')['token']",
    ],
)
def test_dynamic_connection_getattr_fails_closed(expression: str) -> None:
    assert not memo_support(
        _node(),
        f"def run(ctx):\n    return {expression}\n",
        connection_key="cms",
        connection_identity_complete=True,
    ).supported


@pytest.mark.parametrize(
    "field",
    ["base_url", "app_id", "login_url", "auth_url", "token_url"],
)
@pytest.mark.parametrize("route", ["ctx", "runtime", "service"])
def test_public_connection_fields_are_supported(field: str, route: str) -> None:
    if route == "ctx":
        expression = f"ctx.config['connection_config']['{field}']"
    elif route == "runtime":
        expression = f"runtime['node_config']['connection_config']['{field}']"
    else:
        expression = f"ctx.service_config('cms')['{field}']"
    assert memo_support(
        _node(),
        f"def run(ctx):\n    return {expression}\n",
        connection_key="cms",
        connection_identity_complete=True,
    ).supported


def test_nested_client_params_alias_fails_closed() -> None:
    code = (
        "def run(ctx):\n"
        "    params = ctx.config['connection_config']['client_params']\n"
        "    return params['token']\n"
    )
    assert (
        memo_support(_node(), code, connection_key="cms", connection_identity_complete=True).reason
        == "unaccounted_connection_material"
    )


@pytest.mark.parametrize(
    ("assignment", "observation"),
    [
        ("ctx.config['connection_config']['base_url']", "params['nested']"),
        ("runtime['node_config']['connection_config']['base_url']", "params.items()"),
        ("ctx.service_config('cms')['base_url']", "json.dumps(params)"),
    ],
)
def test_public_value_aliases_cannot_be_renested_or_serialized(
    assignment: str, observation: str
) -> None:
    code = f"import json\ndef run(ctx):\n    params = {assignment}\n    return {observation}\n"
    assert (
        memo_support(_node(), code, connection_key="cms", connection_identity_complete=True).reason
        == "unaccounted_connection_material"
    )


def test_actual_non_scalar_public_identity_fails_closed() -> None:
    assert (
        memo_support(
            _node(), "def run(ctx):\n    return None\n", invalid_public_fields={"base_url"}
        ).reason
        == "non_scalar_public_config"
    )


def test_public_connection_endpoint_and_declared_payload_are_supported() -> None:
    code = (
        "import requests\n"
        "def run(ctx):\n"
        "    endpoint = ctx.config['connection_config']['base_url']\n"
        "    payload = ctx.artifacts.read_json_object('input.json')\n"
        "    return requests.post(endpoint, json=payload)\n"
    )
    assert memo_support(
        _node(
            ("input.json",),
        ),
        code,
        connection_key="cms",
        connection_identity_complete=True,
    ).supported


def test_asr_helper_with_public_endpoint_and_declared_payload_is_supported() -> None:
    code = (
        "from workspace_libs.http_client import fetch_json\n"
        "def run(ctx):\n"
        "    endpoint = ctx.config['connection_config']['base_url']\n"
        "    payload = ctx.artifacts.read_json_object('input.json')\n"
        "    return fetch_json(endpoint, payload, None, service='asr')\n"
    )
    assert memo_support(
        _node(
            ("input.json",),
        ),
        code,
        connection_key="cms",
        connection_identity_complete=True,
    ).supported


def test_business_nonsecret_config_projection_remains_supported() -> None:
    assert memo_support(_node(), "def run(ctx):\n    return ctx.config['language']\n").supported
