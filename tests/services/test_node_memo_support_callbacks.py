from __future__ import annotations

import pytest

from server.app.services.node_memo_support import memo_support
from server.app.workflows.schema import WorkflowNode

pytestmark = pytest.mark.no_db


def _node() -> WorkflowNode:
    return WorkflowNode(key="step", label="Step", capability="", memoize=True, outputs=["out.json"])


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("def run(ctx):\n    return sorted([enumerate(['a'])], key=str)\n", "unsupported_callback"),
        (
            "def run(ctx):\n    return sorted([zip(['a'], ['b'])], key=str)\n",
            "unsupported_callback",
        ),
        ("def run(ctx):\n    return min([enumerate(['a'])], key=str)\n", "unsupported_callback"),
        ("def run(ctx):\n    return max([zip(['a'], ['b'])], key=str)\n", "unsupported_callback"),
        (
            "def run(ctx):\n    return sorted(['a'], key=lambda value: value)\n",
            "unsupported_callback",
        ),
        ("def run(ctx):\n    return min(['a'], key=repr)\n", "unsupported_callback"),
        (
            "import math\ndef run(ctx):\n    return max([1.0], key=math.sqrt)\n",
            "unsupported_callback",
        ),
        ("import re\ndef run(ctx):\n    return re.sub('a', str, 'a')\n", "unsupported_callback"),
        ("import re\ndef run(ctx):\n    return re.subn('a', str, 'a')\n", "unsupported_callback"),
        (
            "import re\ndef run(ctx):\n    return re.sub('a', lambda match: 'b', 'a')\n",
            "unsupported_callback",
        ),
        (
            "def run(ctx):\n    len = str\n    return sorted(['b', 'a'], key=len)\n",
            "unsupported_callback",
        ),
        (
            "def run(ctx):\n    len = str\n    return min(['b', 'a'], key=len)\n",
            "unsupported_callback",
        ),
        (
            "def run(ctx):\n    len = str\n    return max(['b', 'a'], key=len)\n",
            "unsupported_callback",
        ),
        (
            "def run(ctx):\n    result = sorted(['b', 'a'], key=len)\n    len = str\n    return result\n",
            "unsupported_callback",
        ),
        ("def run(ctx, len):\n    return sorted(['b', 'a'], key=len)\n", "unsupported_callback"),
        (
            "def run(ctx):\n    len: object = str\n    return sorted(['b', 'a'], key=len)\n",
            "unsupported_callback",
        ),
        (
            "def len(value):\n    return value\ndef run(ctx):\n    return sorted(['b', 'a'], key=len)\n",
            "unsupported_callback",
        ),
        (
            "from json import dumps as len\ndef run(ctx):\n    return sorted(['b', 'a'], key=len)\n",
            "unsupported_callback",
        ),
        (
            "def run(ctx):\n    for len in [str]:\n        pass\n    return sorted(['b', 'a'], key=len)\n",
            "unsupported_statement",
        ),
        ("def run(ctx):\n    return filter(str, ['a'])\n", "unsupported_callback"),
        ("def run(ctx):\n    return map(str, ['a'])\n", "unsupported_callback"),
        (
            "import functools\ndef run(ctx):\n    return functools.reduce(str, ['a'])\n",
            "unsupported_import",
        ),
    ],
)
def test_unproven_callbacks_fail_closed(code: str, reason: str) -> None:
    assert memo_support(_node(), code).reason == reason


@pytest.mark.parametrize(
    "expression",
    [
        "sorted(['b', 'a'])",
        "sorted(['bbb', 'a', 'cc'], key=len)",
        "min(['bbb', 'a', 'cc'], key=len)",
        "max(['bbb', 'a', 'cc'], key=len)",
        "sorted(['b', 'a'], key=None)",
    ],
)
def test_deterministic_sort_key_is_supported(expression: str) -> None:
    assert memo_support(_node(), f"def run(ctx):\n    return {expression}\n").supported


def test_other_function_local_len_does_not_shadow_builtin() -> None:
    code = (
        "def helper():\n"
        "    len = str\n"
        "def run(ctx):\n"
        "    return sorted(['bbb', 'a', 'cc'], key=len)\n"
    )
    assert memo_support(_node(), code).supported


@pytest.mark.parametrize(
    "expression",
    [
        "re.sub('a', 'b', 'a')",
        "re.subn('a', 'b', 'a')",
        "re.sub(pattern='a', repl='b', string='a')",
    ],
)
def test_literal_regex_replacement_is_supported(expression: str) -> None:
    assert memo_support(_node(), f"import re\ndef run(ctx):\n    return {expression}\n").supported
