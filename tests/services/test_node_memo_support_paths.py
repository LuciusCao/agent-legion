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


def _path_code(imports: str, expression: str, setup: str = "") -> str:
    return (
        imports
        + "def run(ctx):\n"
        + setup
        + f"    value = {expression}.read_text()\n"
        + "    return ctx.artifacts.path('out.json').write_text(value)\n"
    )


@pytest.mark.parametrize(
    ("imports", "expression"),
    [
        ("from pathlib import Path\n", "Path(ctx.artifacts.path('input.json'))"),
        ("from pathlib import Path as P\n", "P(ctx.artifacts.path('input.json'))"),
        ("import pathlib as path_alias\n", "path_alias.Path(ctx.artifacts.path('input.json'))"),
        ("from pathlib import PurePath\n", "PurePath(ctx.artifacts.path('input.json'))"),
        ("", "LocalPath(ctx.artifacts.path('input.json'))"),
    ],
    ids=["direct", "import-alias", "module-alias", "pure-path", "local-import"],
)
def test_single_declared_input_path_constructor_is_supported(imports: str, expression: str) -> None:
    setup = (
        "    from pathlib import Path as LocalPath\n" if expression.startswith("LocalPath") else ""
    )
    assert memo_support(_node(("input.json",)), _path_code(imports, expression, setup)).supported


@pytest.mark.parametrize(
    ("imports", "expression"),
    [
        (
            "from pathlib import Path\n",
            "Path(ctx.artifacts.path('input.json'), '/tmp/unkeyed.txt')",
        ),
        ("from pathlib import Path\n", "Path(ctx.artifacts.path('input.json'), 'child.txt')"),
        ("from pathlib import Path\n", "Path(ctx.artifacts.path('input.json'), '.')"),
        ("from pathlib import Path\n", "Path(ctx.artifacts.path('input.json'), **{})"),
        (
            "from pathlib import Path\n",
            "Path(ctx.artifacts.path('input.json'), root='/tmp/unkeyed.txt')",
        ),
        (
            "from pathlib import Path\n",
            "Path(ctx.artifacts.path('input.json', '/tmp/unkeyed.txt'))",
        ),
        ("from pathlib import Path\n", "Path(ctx.artifacts.path('input.json', **{}))"),
        ("from pathlib import Path\n", "Path(ctx.artifacts.path('input.json', *[]))"),
        (
            "from pathlib import Path\n",
            "Path(ctx.artifacts.path('input.json'), **{'root': '/tmp/unkeyed.txt'})",
        ),
        ("from pathlib import Path\n", "Path(ctx.artifacts.path('input.json'), *[])"),
        (
            "from pathlib import Path\n",
            "Path(ctx.artifacts.path('input.json'), *['/tmp/unkeyed.txt'])",
        ),
        ("from pathlib import Path\n", "Path(*[ctx.artifacts.path('input.json')])"),
        (
            "from pathlib import Path as P\n",
            "P(ctx.artifacts.path('input.json'), '/tmp/unkeyed.txt')",
        ),
        (
            "import pathlib as path_alias\n",
            "path_alias.Path(ctx.artifacts.path('input.json'), '/tmp/unkeyed.txt')",
        ),
        (
            "from pathlib import PurePath\n",
            "PurePath(ctx.artifacts.path('input.json'), '/tmp/unkeyed.txt')",
        ),
        ("from pathlib import Path\n", "Path()"),
        ("from pathlib import Path\n", "Path('input.json')"),
        ("", "Path(ctx.artifacts.path('input.json'))"),
        ("", "pathlib.Path(ctx.artifacts.path('input.json'))"),
        ("from pathlib import PosixPath\n", "PosixPath(ctx.artifacts.path('input.json'))"),
        (
            "from pathlib import PureWindowsPath\n",
            "PureWindowsPath(ctx.artifacts.path('input.json'))",
        ),
        (
            "from pathlib import Path\n",
            "Path(ctx.artifacts.path('input.json')).joinpath('/tmp/unkeyed.txt')",
        ),
        ("", "(ctx.artifacts.path('input.json') / '/tmp/unkeyed.txt')"),
    ],
    ids=[
        "absolute-override",
        "relative-child",
        "relative-dot",
        "empty-keyword-unpacking",
        "keyword-argument",
        "nested-extra-argument",
        "nested-empty-keyword-unpacking",
        "nested-empty-variadic",
        "keyword-unpacking",
        "empty-variadic",
        "absolute-variadic",
        "starred-declared-input",
        "import-alias-absolute",
        "module-alias-absolute",
        "pure-path-absolute",
        "zero-arguments",
        "unproven-string",
        "unimported-path",
        "unimported-pathlib",
        "related-posix-path",
        "related-pure-windows-path",
        "joinpath-composition",
        "operator-composition",
    ],
)
def test_unproven_path_construction_is_unsupported(imports: str, expression: str) -> None:
    support = memo_support(_node(("input.json",)), _path_code(imports, expression))
    assert not support.supported
    assert support.reason == "unaccounted_file_io"


def test_bound_path_constructor_cannot_bypass_argument_proof() -> None:
    code = _path_code(
        "from pathlib import Path\n",
        "constructor(ctx.artifacts.path('input.json'), '/tmp/unkeyed.txt')",
        "    constructor = Path\n",
    )
    assert not memo_support(_node(("input.json",)), code).supported


@pytest.mark.parametrize(
    ("prefix", "constructor"),
    [
        (
            "from pathlib import Path\ndef Path(path):\n    return path / '/tmp/unkeyed.txt'\n",
            "Path",
        ),
        (
            "def Path(path):\n    return path / '/tmp/unkeyed.txt'\nfrom pathlib import Path\n",
            "Path",
        ),
        (
            "from pathlib import PurePath\ndef PurePath(path):\n    return path / '/tmp/unkeyed.txt'\n",
            "PurePath",
        ),
        (
            "from pathlib import Path as P\ndef P(path):\n    return path / '/tmp/unkeyed.txt'\n",
            "P",
        ),
        (
            "import pathlib as p\ndef p(path):\n    return path / '/tmp/unkeyed.txt'\n",
            "p.Path",
        ),
        (
            "import pathlib\ndef pathlib(path):\n    return path / '/tmp/unkeyed.txt'\n",
            "pathlib.Path",
        ),
    ],
    ids=[
        "function-after",
        "function-before",
        "pure-path",
        "import-alias",
        "module-alias",
        "plain-module",
    ],
)
def test_module_function_shadowing_invalidates_path_constructor(
    prefix: str, constructor: str
) -> None:
    code = _path_code(prefix, f"{constructor}(ctx.artifacts.path('input.json'))")
    support = memo_support(_node(("input.json",)), code)
    assert not support.supported
    assert support.reason == "unaccounted_file_io"


@pytest.mark.parametrize(
    ("prefix", "helper_body", "constructor"),
    [
        ("from pathlib import Path\n", "    len = str\n", "Path"),
        ("from pathlib import Path\n", "    Path = str\n", "Path"),
        ("import pathlib\n", "    pathlib = str\n", "pathlib.Path"),
        ("from pathlib import Path\n", "    from pathlib import PurePath as Path\n", "Path"),
    ],
    ids=["unrelated-name", "local-path", "local-plain-module", "local-re-import"],
)
def test_function_local_binding_preserves_valid_path_constructor_in_other_scope(
    prefix: str, helper_body: str, constructor: str
) -> None:
    code = _path_code(
        prefix + "def helper():\n" + helper_body,
        f"{constructor}(ctx.artifacts.path('input.json'))",
    )
    assert memo_support(_node(("input.json",)), code).supported


@pytest.mark.parametrize(
    "code",
    [
        _path_code(
            "",
            "ctx.artifacts.path(runtime['inputs'][0])",
            "    runtime = {'inputs': ['/tmp/architecture-budgets.json']}\n",
        ),
        _path_code("def runtime():\n    return None\n", "ctx.artifacts.path(runtime['inputs'][0])"),
        _path_code("", "ctx.artifacts.path(other['inputs'][0])", "    other = runtime\n"),
        _path_code("", "ctx.artifacts.path(runtime['inputs'][0])", "    import json as runtime\n"),
        (
            "def run(ctx, runtime):\n"
            "    value = ctx.artifacts.path(runtime['inputs'][0]).read_text()\n"
            "    return ctx.artifacts.path('out.json').write_text(value)\n"
        ),
    ],
    ids=["local-assignment", "module-function", "alias", "local-import", "parameter"],
)
def test_bound_runtime_cannot_impersonate_platform_source(code: str) -> None:
    assert not memo_support(_node(("input.json",)), code).supported


def test_unbound_runtime_declaration_projection_isolated_from_helper_local_binding() -> None:
    code = _path_code(
        "def helper():\n    runtime = {'inputs': ['/tmp/architecture-budgets.json']}\n",
        "ctx.artifacts.path(runtime['inputs'][0])",
    )
    assert memo_support(_node(("input.json",)), code).supported


@pytest.mark.parametrize(
    "expression",
    [
        "runtime['expected_outputs'][0]",
        "runtime['node_config']['language']",
        "runtime.get('node_config').get('language')",
        "runtime['capability']",
        "runtime.get('capability', '')",
    ],
    ids=["expected-outputs", "node-config", "node-config-get", "capability", "capability-get"],
)
def test_bound_runtime_rejects_every_platform_projection(expression: str) -> None:
    code = f"def run(ctx):\n    runtime = {{}}\n    return {expression}\n"
    assert not memo_support(_node(("input.json",)), code).supported
