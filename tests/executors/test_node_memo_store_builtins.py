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
    ("binding", "call"),
    [
        ("len = str", "len(enumerate(['a']))"),
        ("sorted = str", "sorted([enumerate(['a'])])"),
        ("min = str", "min([enumerate(['a'])])"),
        ("max = str", "max([enumerate(['a'])])"),
    ],
)
def test_rebound_builtin_address_output_never_stores(
    job_db: JobQueries, tmp_path: Path, binding: str, call: str
) -> None:
    code = (
        "def run(ctx):\n"
        f"    {binding}\n"
        f"    return ctx.artifacts.write_json('out.json', {{'value': {call}}})\n"
    )
    first = _case(job_db, tmp_path, code=code)
    first_payload = _execute(first, tmp_path, code)
    second = _case(
        job_db,
        tmp_path,
        code=code,
        workspace_id=first.workspace_id,
        reuse_workspace=True,
    )
    second_payload = _execute(second, tmp_path, code)

    assert first_payload != second_payload
    assert _fingerprint(first, code) == _fingerprint(second, code)

    _finish(first, first_payload)
    _finish(second, second_payload)

    assert _counts(first) == (0, 0)
    assert _counts(second) == (0, 0)


def test_unshadowed_builtin_len_stores_complete_result(job_db: JobQueries, tmp_path: Path) -> None:
    code = "def run(ctx):\n    return ctx.artifacts.write_json('out.json', {'value': len(['a', 'bb'])})\n"
    case = _case(job_db, tmp_path, code=code)
    payload = _execute(case, tmp_path, code)
    assert json.loads(payload) == {"value": 2}

    _finish(case, payload)

    assert _counts(case) == (1, 1)
    assert _entries(case)[0]["fingerprint_hash"] == _fingerprint(case, code)
