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
    ("binding", "key"),
    [("", "str"), ("    len = str\n", "len")],
    ids=["direct-str", "shadowed-len"],
)
def test_heap_layout_address_order_never_stores(
    job_db: JobQueries, tmp_path: Path, binding: str, key: str
) -> None:
    code = (
        "def run(ctx):\n"
        f"{binding}"
        "    left = enumerate(['a', 'b'])\n"
        "    right = enumerate(['a', 'b'])\n"
        f"    ordered = sorted([left, right], key={key})\n"
        "    return ctx.artifacts.write_json('out.json', {'left_first': ordered[0] is left})\n"
    )
    first = _case(job_db, tmp_path, code=code)
    first_payload = _execute(first, tmp_path, code)
    heap_padding = None
    for attempt in range(32):
        heap_padding = enumerate(["heap-slot", attempt])
        second_payload = _execute(first, tmp_path, code)
        if second_payload != first_payload:
            break
    else:
        pytest.fail("heap padding did not produce the required address-order variant")
    second = _case(
        job_db,
        tmp_path,
        code=code,
        workspace_id=first.workspace_id,
        reuse_workspace=True,
    )

    first_value = json.loads(first_payload)["left_first"]
    second_value = json.loads(second_payload)["left_first"]
    assert first_value is not second_value
    assert {first_value, second_value} == {True, False}
    assert heap_padding is not None
    assert _fingerprint(first, code) == _fingerprint(second, code)

    _finish(first, first_payload)
    _finish(second, second_payload)

    assert _counts(first) == (0, 0)
    assert _counts(second) == (0, 0)


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("sorted(['b', 'a'])", ["a", "b"]),
        ("sorted(['bbb', 'a', 'cc'], key=len)", ["a", "cc", "bbb"]),
        ("min(['bbb', 'a', 'cc'], key=len)", "a"),
        ("max(['bbb', 'a', 'cc'], key=len)", "bbb"),
    ],
)
def test_deterministic_sort_callback_stores_complete_result(
    job_db: JobQueries, tmp_path: Path, expression: str, expected: object
) -> None:
    code = f"def run(ctx):\n    return ctx.artifacts.write_json('out.json', {{'value': {expression}}})\n"
    case = _case(job_db, tmp_path, code=code)
    payload = _execute(case, tmp_path, code)
    assert json.loads(payload) == {"value": expected}

    _finish(case, payload)

    assert _counts(case) == (1, 1)
    assert _entries(case)[0]["fingerprint_hash"] == _fingerprint(case, code)
