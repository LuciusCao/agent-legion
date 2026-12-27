from __future__ import annotations

import json
from pathlib import Path

import pytest

from server.app.jobs import JobQueries
from tests.executors.node_memo_store_helpers import (
    _case,
    _counts,
    _entries,
    _execute,
    _fingerprint,
    _finish,
)


@pytest.mark.parametrize(
    "config_expression",
    ["ctx.config['timeout_seconds']", "runtime['node_config']['timeout_seconds']"],
)
def test_timeout_invariant_fingerprint_cannot_store_different_outputs(
    job_db: JobQueries, tmp_path: Path, config_expression: str
) -> None:
    code = (
        "def run(ctx):\n"
        f"    return ctx.artifacts.write_json('out.json', {{'timeout': {config_expression}}})\n"
    )
    short = _case(job_db, tmp_path, code=code, timeout_seconds=1)
    long = _case(job_db, tmp_path, code=code, timeout_seconds=600)
    short_payload = _execute(short, tmp_path, code)
    long_payload = _execute(long, tmp_path, code)

    assert json.loads(short_payload) == {"timeout": 1}
    assert json.loads(long_payload) == {"timeout": 600}
    assert short_payload != long_payload
    assert _fingerprint(short, code, "memo-determinism") == _fingerprint(
        long, code, "memo-determinism"
    )

    _finish(short, short_payload)
    _finish(long, long_payload)

    assert _counts(short) == (0, 0)
    assert _counts(long) == (0, 0)


def test_json_hook_address_output_finishes_without_store(
    job_db: JobQueries, tmp_path: Path
) -> None:
    code = (
        "import json\n"
        "def run(ctx):\n"
        "    left = enumerate(['a', 'b'])\n"
        "    right = enumerate(['a', 'b'])\n"
        "    value = [json.dumps(left, default=str), json.dumps(right, default=str)]\n"
        "    return ctx.artifacts.write_json('out.json', value)\n"
    )
    case = _case(job_db, tmp_path, code=code)
    payload = _execute(case, tmp_path, code)
    first, second = json.loads(payload)
    assert first != second and "0x" in first and "0x" in second

    _finish(case, payload)

    assert _entries(case) == []
    assert _counts(case) == (0, 0)


def test_deterministic_json_without_hook_stores_complete_result(
    job_db: JobQueries, tmp_path: Path
) -> None:
    code = (
        "import json\n"
        "def run(ctx):\n"
        "    value = json.dumps({'input': 'x'}, sort_keys=True)\n"
        "    return ctx.artifacts.write_text('out.json', value)\n"
    )
    case = _case(job_db, tmp_path, code=code)
    payload = _execute(case, tmp_path, code)
    assert payload == b'{"input": "x"}'

    _finish(case, payload)

    assert _counts(case) == (1, 1)
    assert _entries(case)[0]["fingerprint_hash"] == _fingerprint(case, code)
