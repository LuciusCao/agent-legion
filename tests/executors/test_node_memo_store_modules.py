from __future__ import annotations

import json
from pathlib import Path

import pytest

from server.app.jobs import JobQueries
from server.app.services.node_memo_support import memo_support
from tests.executors.node_memo_store_helpers import (
    _case,
    _counts,
    _execute,
    _finish,
)


@pytest.mark.parametrize(
    "code",
    [
        (
            "import re\n"
            "def run(ctx):\n"
            "    return ctx.artifacts.write_json('out.json', "
            "{'allocated': re.enum.sys.getallocatedblocks()})\n"
        ),
        (
            "import re as regex\n"
            "def run(ctx):\n"
            "    return ctx.artifacts.write_json('out.json', "
            "{'allocated': regex.enum.sys.getallocatedblocks()})\n"
        ),
        (
            "import re\n"
            "def run(ctx):\n"
            "    internal = re.enum\n"
            "    return ctx.artifacts.write_json('out.json', "
            "{'allocated': internal.sys.getallocatedblocks()})\n"
        ),
        (
            "import re\n"
            "def run(ctx):\n"
            "    return ctx.artifacts.write_json('out.json', "
            "{'value': re.sub.__call__('a', 'b', 'a')})\n"
        ),
        (
            "import math\n"
            "def run(ctx):\n"
            "    return ctx.artifacts.write_json('out.json', {'value': math.sqrt.__call__(4)})\n"
        ),
    ],
    ids=[
        "direct",
        "import-alias",
        "bound-alias",
        "re-function-attribute",
        "math-function-attribute",
    ],
)
def test_module_process_state_and_internal_chains_never_store(
    job_db: JobQueries, tmp_path: Path, code: str
) -> None:
    case = _case(job_db, tmp_path, code=code)
    support = memo_support(case.node, code)
    payload = _execute(case, tmp_path, code)
    _finish(case, payload)

    assert (support.supported, _counts(case)) == (False, (0, 0))


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (
            "import re as regex\n"
            "def run(ctx):\n"
            "    return ctx.artifacts.write_json('out.json', {'value': regex.sub('a', 'b', 'a')})\n",
            {"value": "b"},
        ),
        (
            "import math as m\n"
            "def run(ctx):\n"
            "    return ctx.artifacts.write_json('out.json', {'value': m.sqrt(4)})\n",
            {"value": 2.0},
        ),
        (
            "import json\n"
            "def run(ctx):\n"
            "    serialize = json.dumps\n"
            "    return ctx.artifacts.write_text('out.json', serialize({'input': 'x'}, sort_keys=True))\n",
            {"input": "x"},
        ),
        (
            "import re\n"
            "def run(ctx):\n"
            "    substitute = re.subn\n"
            "    return ctx.artifacts.write_json('out.json', {'value': substitute('a', 'b', 'a')})\n",
            {"value": ["b", 1]},
        ),
    ],
    ids=["re-import-alias", "math-import-alias", "json-bound-alias", "re-bound-alias"],
)
def test_exact_module_path_aliases_store_complete_result(
    job_db: JobQueries, tmp_path: Path, code: str, expected: object
) -> None:
    case = _case(job_db, tmp_path, code=code)
    payload = _execute(case, tmp_path, code)
    assert json.loads(payload) == expected

    _finish(case, payload)

    assert _counts(case) == (1, 1)


@pytest.mark.parametrize(
    "code",
    [
        (
            "import re\n"
            "def run(ctx):\n"
            "    return ctx.artifacts.write_json('out.json', {'pattern': re.compile('a').pattern})\n"
        ),
        (
            "from re import compile as compile_pattern\n"
            "def run(ctx):\n"
            "    return ctx.artifacts.write_json('out.json', {'pattern': compile_pattern('a').pattern})\n"
        ),
        (
            "import re\n"
            "def run(ctx):\n"
            "    compile_pattern = re.compile\n"
            "    return ctx.artifacts.write_json('out.json', {'pattern': compile_pattern('a').pattern})\n"
        ),
    ],
    ids=["direct", "import-alias", "bound-alias"],
)
def test_re_compile_never_stores(job_db: JobQueries, tmp_path: Path, code: str) -> None:
    case = _case(job_db, tmp_path, code=code)
    support = memo_support(case.node, code)
    payload = _execute(case, tmp_path, code)
    _finish(case, payload)

    assert (support.supported, _counts(case)) == (False, (0, 0))
