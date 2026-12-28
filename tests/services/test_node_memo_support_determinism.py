from __future__ import annotations

import pytest

from server.app.services.node_memo_support import memo_support
from server.app.workflows.schema import WorkflowNode

pytestmark = pytest.mark.no_db


def _node() -> WorkflowNode:
    return WorkflowNode(
        key="step",
        label="Step",
        capability="",
        memoize=True,
        memoize_external_compute=True,
        outputs=["out.json"],
    )


@pytest.mark.parametrize(
    ("expression", "reason"),
    [
        ("ctx.config['timeout_seconds']", "unaccounted_timeout_config"),
        ("ctx.config.get('timeout_seconds')", "unaccounted_timeout_config"),
        ("ctx.config.get('timeout_seconds', 600)", "unaccounted_timeout_config"),
        ("ctx.config[key]", "unaccounted_timeout_config"),
        ("runtime['node_config']['timeout_seconds']", "unaccounted_timeout_config"),
        ("runtime.get('node_config')['timeout_seconds']", "unaccounted_timeout_config"),
        ("runtime['node_config'].get('timeout_seconds')", "unaccounted_timeout_config"),
        ("runtime.get('node_config').get('timeout_seconds')", "unaccounted_timeout_config"),
        ("ctx.config", "unaccounted_config_value"),
        ("runtime['node_config']", "unaccounted_config_value"),
        ("runtime.get('node_config')", "unaccounted_config_value"),
        ("json.dumps(ctx.config)", "unaccounted_config_value"),
        ("json.dumps(runtime['node_config'])", "unaccounted_config_value"),
        ("json.dumps(runtime.get('node_config'))", "unaccounted_config_value"),
    ],
)
def test_timeout_and_whole_config_observation_fail_closed(expression: str, reason: str) -> None:
    code = f"import json\ndef run(ctx, key):\n    return {expression}\n"
    assert memo_support(_node(), code).reason == reason


@pytest.mark.parametrize(
    "expression",
    [
        "ctx.service_config('cms')",
        "ctx.service_config(section='cms')",
    ],
)
def test_whole_service_config_fails_closed(expression: str) -> None:
    assert (
        memo_support(
            _node(),
            f"def run(ctx):\n    return {expression}\n",
            connection_key="cms",
            connection_identity_complete=True,
        ).reason
        == "unaccounted_config_value"
    )


@pytest.mark.parametrize(
    "expression",
    [
        "ctx.service_config('cms')['timeout_seconds']",
        "ctx.service_config('cms').get('timeout_seconds')",
        "ctx.service_config(section='cms').get('timeout_seconds')",
    ],
)
def test_service_config_timeout_fails_closed(expression: str) -> None:
    assert (
        memo_support(
            _node(),
            f"def run(ctx):\n    return {expression}\n",
            connection_key="cms",
            connection_identity_complete=True,
        ).reason
        == "unaccounted_timeout_config"
    )


@pytest.mark.parametrize(
    "code",
    [
        "import json\ndef run(ctx):\n    return json.dumps(enumerate(['a']), default=str)\n",
        "import json\ndef run(ctx):\n    return json.dumps(zip(['a'], ['b']), default=str)\n",
        "import json\nimport re\ndef run(ctx):\n    match = re.match('a', 'a')\n    return json.dumps(match, default=str)\n",
        "import json\ndef run(ctx):\n    return json.JSONEncoder(default=str)\n",
        "import json\ndef run(ctx):\n    return json.JSONEncoder(default=str).encode(enumerate(['a']))\n",
        "import json\ndef run(ctx):\n    return json.JSONEncoder(default=str).encode(zip(['a'], ['b']))\n",
        "import json\ndef run(ctx):\n    return json.dumps({}, default=lambda value: str(value))\n",
        "import json\ndef run(ctx):\n    return json.dumps({}, cls=json.JSONEncoder)\n",
        "import json\ndef run(ctx):\n    return json.loads('{}', object_hook=str)\n",
        "import json\ndef run(ctx):\n    return json.loads('{}', parse_float=str)\n",
    ],
)
def test_json_callbacks_and_hooks_fail_closed(code: str) -> None:
    assert memo_support(_node(), code).reason == "unsupported_json_hook"


@pytest.mark.parametrize(
    "code",
    [
        "import json\ndef run(ctx):\n    return ctx.artifacts.write_text('out.json', json.dumps({'input': 'x'}, sort_keys=True))\n",
        "import json\ndef run(ctx):\n    return ctx.artifacts.write_text('out.json', json.dumps({'input': 'x'}, default=None))\n",
        "import json\ndef run(ctx):\n    encoder = json.JSONEncoder()\n    return ctx.artifacts.write_text('out.json', encoder.encode({'input': 'x'}))\n",
        "import json\ndef run(ctx):\n    encoder = json.JSONEncoder(default=None)\n    return ctx.artifacts.write_text('out.json', ''.join(encoder.iterencode({'input': 'x'})))\n",
        "import json\ndef run(ctx):\n    value = json.loads('{\"input\": \"x\"}')\n    return ctx.artifacts.write_json('out.json', value)\n",
    ],
)
def test_deterministic_json_without_callbacks_is_supported(code: str) -> None:
    assert memo_support(_node(), code).supported
