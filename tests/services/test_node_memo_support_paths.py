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


def _root(name: str) -> str:
    if name == "ctx":
        return "ctx.config"
    if name == "runtime":
        return "runtime['node_config']"
    if name == "runtime_get":
        return "runtime.get('node_config')"
    return "ctx.service_config('cms')"


def _access(root: str, key: str, style: str) -> str:
    return f"{root}.get('{key}')" if style == "get" else f"{root}['{key}']"


def _expression(root: str, first: str, second: str, field: str) -> str:
    return _access(_access(_root(root), "connection_config", first), field, second)


@pytest.mark.parametrize("root", ["ctx", "runtime", "runtime_get"])
@pytest.mark.parametrize("first", ["get", "subscript"])
@pytest.mark.parametrize("second", ["get", "subscript"])
@pytest.mark.parametrize("field", ["client_params", "nonce", "token"])
def test_mixed_connection_paths_fail_closed(root: str, first: str, second: str, field: str) -> None:
    code = f"def run(ctx):\n    return {_expression(root, first, second, field)}\n"
    assert (
        memo_support(_node(), code, connection_key="cms", connection_identity_complete=True).reason
        == "unaccounted_connection_material"
    )


@pytest.mark.parametrize("root", ["ctx", "runtime", "runtime_get"])
@pytest.mark.parametrize("first", ["get", "subscript"])
@pytest.mark.parametrize("second", ["get", "subscript"])
def test_mixed_public_base_url_paths_are_supported(root: str, first: str, second: str) -> None:
    expression = _expression(root, first, second, "base_url")
    assert memo_support(
        _node(),
        f"def run(ctx):\n    return {expression}\n",
        connection_key="cms",
        connection_identity_complete=True,
    ).supported


@pytest.mark.parametrize("style", ["get", "subscript"])
@pytest.mark.parametrize("field", ["client_params", "nonce", "token"])
def test_service_connection_paths_fail_closed(style: str, field: str) -> None:
    expression = _access(_root("service"), field, style)
    assert (
        memo_support(
            _node(),
            f"def run(ctx):\n    return {expression}\n",
            connection_key="cms",
            connection_identity_complete=True,
        ).reason
        == "unaccounted_connection_material"
    )


@pytest.mark.parametrize("style", ["get", "subscript"])
def test_service_public_base_url_paths_are_supported(style: str) -> None:
    expression = _access(_root("service"), "base_url", style)
    assert memo_support(
        _node(),
        f"def run(ctx):\n    return {expression}\n",
        connection_key="cms",
        connection_identity_complete=True,
    ).supported


@pytest.mark.parametrize(
    ("expression", "observation"),
    [
        ("ctx.config.get('connection_config').get('client_params')", "params['stored']"),
        ("ctx.config.get('connection_config')['client_params']", "json.dumps(params)"),
        (
            "runtime.get('node_config').get('connection_config').get('client_params')",
            "params['stored']",
        ),
        ("runtime['node_config'].get('connection_config')['client_params']", "json.dumps(params)"),
        ("ctx.service_config('cms').get('client_params')", "list(params.items())"),
        ("ctx.service_config('cms')['client_params']", "dict(params)"),
    ],
)
def test_connection_aliases_preserve_origin(expression: str, observation: str) -> None:
    code = f"import json\ndef run(ctx):\n    params = {expression}\n    return {observation}\n"
    assert (
        memo_support(_node(), code, connection_key="cms", connection_identity_complete=True).reason
        == "unaccounted_connection_material"
    )


@pytest.mark.parametrize(
    "expression",
    [
        "ctx.config.get('connection_config', {}).get('client_params', {})",
        "runtime.get('node_config').get('connection_config', {}).get('nonce', '')",
        "ctx.service_config('cms').get('client_params', {})",
    ],
)
def test_literal_defaults_do_not_launder_connection_origin(expression: str) -> None:
    assert (
        memo_support(
            _node(),
            f"def run(ctx):\n    return {expression}\n",
            connection_key="cms",
            connection_identity_complete=True,
        ).reason
        == "unaccounted_connection_material"
    )


def test_literal_default_public_value_is_supported() -> None:
    assert memo_support(
        _node(),
        "def run(ctx):\n    return ctx.config.get('connection_config').get('base_url', '')\n",
        connection_key="cms",
        connection_identity_complete=True,
    ).supported


@pytest.mark.parametrize(
    "expression",
    [
        "ctx.config.get('connection_config').get('client_params').get('base_url')",
        "runtime['node_config'].get('connection_config')['client_params']['base_url']",
        "ctx.config.get('connection_config').get('base_url').get('nested')",
        "ctx.service_config('cms').get('client_params').get('base_url')",
        "ctx.service_config('cms').get('connection_config').get('base_url')",
        "ctx.service_config('cms')['connection_config']['base_url']",
        "ctx.config.get(key).get('base_url')",
        "ctx.config.get('connection_config').get(key)",
        "runtime.get('node_config').get('connection_config').get(key)",
        "ctx.config.get('connection_config').get('base_url', default_factory())",
        "ctx.config.get('connection_config', default_factory()).get('base_url')",
        "ctx.config.get('connection_config', default_factory())['base_url']",
        "runtime.get('node_config').get('connection_config', {}, 'extra').get('base_url')",
        "ctx.config.get('connection_config', default={}).get('base_url')",
        "ctx.service_config('cms').get('base_url', default_factory())",
        "ctx.config.get('api_token').get('base_url')",
    ],
)
def test_deeper_or_dynamic_paths_cannot_launder_origin(expression: str) -> None:
    assert not memo_support(
        _node(),
        f"def run(ctx, key):\n    return {expression}\n",
        connection_key="cms",
        connection_identity_complete=True,
    ).supported


def test_asr_helper_mixed_public_path_and_declared_payload_is_supported() -> None:
    code = (
        "from workspace_libs.http_client import fetch_json\n"
        "def run(ctx):\n"
        "    endpoint = ctx.config.get('connection_config', {}).get('base_url', '')\n"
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
