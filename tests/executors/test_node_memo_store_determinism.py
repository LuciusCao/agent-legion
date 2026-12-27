from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from server.app.jobs import JobQueries
from server.app.services.node_memo import build_effective_config_document
from server.app.services.node_memo_fingerprint import build_fingerprint
from tests.executors.node_memo_store_helpers import (
    SCHEMA,
    MemoCase,
    _authority,
    _case,
    _counts,
    _entries,
    _result,
)
from workspace_libs.code_loader import _load_run_from_source
from workspace_libs.node_sdk import NodeContext


def _execute(case: MemoCase, tmp_path: Path, code: str) -> bytes:
    job_dir = tmp_path / "jobs" / case.workspace_id / case.job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    runtime = {"node_config": dict(case.effective_config), "capability": case.node.capability}
    context = NodeContext({"id": case.job_id}, job_dir, runtime)
    run = _load_run_from_source(code)
    run.__globals__["runtime"] = runtime
    run(context)
    return (job_dir / "out.json").read_bytes()


def _finish(case: MemoCase, payload: bytes) -> None:
    _authority(case, payload=payload)
    assert case.repo.finish(case.claimed.lease_id, _result(case)) is True


def _fingerprint(case: MemoCase, code: str, workspace_id: str | None = None) -> str:
    document = build_effective_config_document(SCHEMA, case.effective_config, {})
    return build_fingerprint(
        workspace_id=workspace_id or case.workspace_id,
        node_key="step",
        code_hash=hashlib.sha256(code.encode()).hexdigest(),
        input_refs=(),
        effective_config=document,
        declared_inputs=(),
        expected_outputs=("out.json",),
        capability="",
    ).fingerprint_hash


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
