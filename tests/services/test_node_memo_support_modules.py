from __future__ import annotations

import pytest

from server.app.services.node_memo_support import memo_support
from server.app.services.node_memo_support_imports import (
    PURE_MODULE_ATTRIBUTES,
    PURE_MODULE_FUNCTIONS,
)
from server.app.workflows.schema import WorkflowNode

pytestmark = pytest.mark.no_db


def _node() -> WorkflowNode:
    return WorkflowNode(key="step", label="Step", capability="", memoize=True, outputs=["out.json"])


def test_re_compile_is_not_registered_as_an_exact_positive() -> None:
    assert "re.compile" not in PURE_MODULE_FUNCTIONS
    assert "re.compile" not in PURE_MODULE_ATTRIBUTES


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (
            "import re\ndef run(ctx):\n    return re.compile('a')\n",
            "nondeterministic_compile",
        ),
        (
            "from re import compile as compile_pattern\ndef run(ctx):\n    return compile_pattern('a')\n",
            "nondeterministic_compile",
        ),
        (
            "import re\ndef run(ctx):\n    compile_pattern = re.compile\n    return compile_pattern('a')\n",
            "unsupported_attribute",
        ),
    ],
    ids=["direct", "import-alias", "bound-alias"],
)
def test_re_compile_keeps_conservative_registry_and_guard_order(code: str, reason: str) -> None:
    assert memo_support(_node(), code).reason == reason


@pytest.mark.parametrize(
    "code",
    [
        "import re\ndef run(ctx):\n    return re.enum.sys.getallocatedblocks()\n",
        "import re as regex\ndef run(ctx):\n    return regex.enum.sys.getallocatedblocks()\n",
        "from re import enum as internal\ndef run(ctx):\n    return internal.sys.getallocatedblocks()\n",
        "import re\ndef run(ctx):\n    internal = re.enum\n    return internal.sys.getallocatedblocks()\n",
        "import math\ndef run(ctx):\n    return math.sys.getallocatedblocks()\n",
        "import re\ndef run(ctx):\n    return re.enum\n",
        "import math\ndef run(ctx):\n    return math.__dict__\n",
        "import re\ndef run(ctx):\n    return re.sub.__globals__\n",
        "import math\ndef run(ctx):\n    return math.sqrt.__name__\n",
        "import re\ndef run(ctx):\n    return re.sub.__call__('a', 'b', 'a')\n",
        "import re as regex\ndef run(ctx):\n    return regex.subn.__call__('a', 'b', 'a')\n",
        "import math\ndef run(ctx):\n    return math.sqrt.__call__(4)\n",
        "import re\ndef run(ctx):\n    callback = re.sub\n    return callback.__call__('a', 'b', 'a')\n",
        "import math\ndef run(ctx):\n    callback = math.sqrt\n    return callback.__call__(4)\n",
        "import re\ndef run(ctx):\n    return re.sub.copy()\n",
        "import math\ndef run(ctx):\n    return math.sqrt.copy()\n",
        "import json\ndef run(ctx):\n    return json.dumps.copy()\n",
        "import re\ndef run(ctx):\n    return re.purge()\n",
        "import math as m\ndef run(ctx):\n    return m.unknown(1)\n",
        "import re as regex\ndef run(ctx):\n    return regex.unknown()\n",
    ],
)
def test_unproven_module_attribute_chains_fail_closed(code: str) -> None:
    assert not memo_support(_node(), code).supported


@pytest.mark.parametrize(
    "code",
    [
        "import re as regex\ndef run(ctx):\n    return regex.sub('a', 'b', 'a')\n",
        "from re import sub as substitute\ndef run(ctx):\n    return substitute('a', 'b', 'a')\n",
        "import re\ndef run(ctx):\n    substitute = re.sub\n    return substitute('a', 'b', 'a')\n",
        "import re\ndef run(ctx):\n    substitute = re.subn\n    return substitute('a', 'b', 'a')\n",
        "import math as m\ndef run(ctx):\n    return m.sqrt(4)\n",
        "from math import sqrt as square_root\ndef run(ctx):\n    return square_root(4)\n",
        "import math\ndef run(ctx):\n    square_root = math.sqrt\n    return square_root(4)\n",
        "import math\ndef run(ctx):\n    return math.pi\n",
        "import re\ndef run(ctx):\n    return re.IGNORECASE\n",
        "import re\ndef run(ctx):\n    return re.escape('a')\n",
        "import json as json_module\ndef run(ctx):\n    return json_module.dumps({'input': 'x'}, sort_keys=True)\n",
        "from json import dumps as serialize\ndef run(ctx):\n    return serialize({'input': 'x'}, sort_keys=True)\n",
        "import json\ndef run(ctx):\n    serialize = json.dumps\n    return serialize({'input': 'x'}, sort_keys=True)\n",
    ],
)
def test_exact_canonical_module_paths_remain_supported(code: str) -> None:
    assert memo_support(_node(), code).supported


@pytest.mark.parametrize(
    "code",
    [
        "from re import sub as substitute\ndef run(ctx):\n    return substitute('a', str, 'a')\n",
        "import re as regex\ndef run(ctx):\n    return regex.subn('a', str, 'a')\n",
        "import re\ndef run(ctx):\n    substitute = re.sub\n    return substitute('a', str, 'a')\n",
    ],
)
def test_canonical_regex_aliases_keep_callback_guards(code: str) -> None:
    assert memo_support(_node(), code).reason == "unsupported_callback"
