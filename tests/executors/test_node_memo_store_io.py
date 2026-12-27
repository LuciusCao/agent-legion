from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from server.app.executors.models import ExecutionContext, ExecutionResult
from server.app.executors.runtime import ExecutionRuntime
from server.app.jobs import JobQueries
from tests.executors.node_memo_store_helpers import (
    MemoCase,
    _authority,
    _case,
    _counts,
)
from workspace_libs.code_loader import _load_run_from_source
from workspace_libs.node_sdk import NodeContext


class _SourceExecutor:
    def execute(self, context: ExecutionContext) -> ExecutionResult:
        runtime = {"node_config": dict(context.node_config), "capability": context.capability}
        node_context = NodeContext({"id": context.job_id}, context.job_dir, runtime)
        run = _load_run_from_source(context.node_code or "")
        run.__globals__["runtime"] = runtime
        run(node_context)
        return ExecutionResult(
            status="completed", exit_code=0, produced_artifacts=context.expected_outputs
        )


def _context(case: MemoCase, tmp_path: Path, code: str) -> ExecutionContext:
    job = case.job_db.get_job(case.job_id)
    assert job is not None
    return ExecutionContext(
        execution_id=case.claimed.execution_id,
        lease_id=case.claimed.lease_id,
        node_run_id=case.claimed.node_run_id,
        executor_id="code",
        workspace_id=case.workspace_id,
        job_id=case.job_id,
        workflow_key=case.workspace_id,
        node_key=case.node.key,
        capability="",
        workspace={"id": case.workspace_id},
        job=job,
        job_dir=tmp_path / "jobs" / case.workspace_id / case.job_id,
        log_path=tmp_path / "logs" / "node.log",
        inputs=tuple(case.node.inputs),
        expected_outputs=tuple(case.node.outputs),
        node_config=case.effective_config,
        node_code=code,
    )


def test_output_path_read_keeps_legacy_execution_and_never_stores(
    job_db: JobQueries, tmp_path: Path
) -> None:
    code = (
        "def run(ctx):\n"
        "    value = ctx.artifacts.path('out.json').read_text()\n"
        "    return ctx.artifacts.write_text('out.json', value)\n"
    )
    case = _case(job_db, tmp_path, code=code)
    context = _context(case, tmp_path, code)
    context.job_dir.mkdir(parents=True)
    context.job_dir.joinpath("out.json").write_text("legacy-output")
    _authority(case, payload=b"legacy-output")

    result = ExecutionRuntime(case.repo, _SourceExecutor()).run(case.claimed, context)

    assert result is not None and result.status == "completed"
    assert context.job_dir.joinpath("out.json").read_text() == "legacy-output"
    assert _counts(case) == (0, 0)


def test_declared_input_path_read_and_output_path_write_store_complete_result(
    job_db: JobQueries, tmp_path: Path
) -> None:
    code = (
        "from pathlib import Path\n"
        "def run(ctx):\n"
        "    value = Path(ctx.artifacts.path('input.json')).read_text()\n"
        "    return ctx.artifacts.path('out.json').write_text(value)\n"
    )
    case = _case(job_db, tmp_path, code=code, inputs=("input.json",))
    context = _context(case, tmp_path, code)
    context.job_dir.mkdir(parents=True)
    context.job_dir.joinpath("input.json").write_text("memo-input")
    _authority(case, payload=b"memo-input")

    result = ExecutionRuntime(case.repo, _SourceExecutor()).run(case.claimed, context)

    assert result is not None and result.status == "completed"
    assert context.job_dir.joinpath("out.json").read_text() == "memo-input"
    assert result.node_memo_input_refs == (
        ("input.json", "sha256:" + hashlib.sha256(b"memo-input").hexdigest()),
    )
    assert _counts(case) == (1, 1)


def _run_unsupported_path_case(
    job_db: JobQueries,
    tmp_path: Path,
    code: str,
    expected_output: bytes,
    *,
    workspace_id: str | None = None,
    reuse_workspace: bool = False,
) -> MemoCase:
    case = _case(
        job_db,
        tmp_path,
        code=code,
        inputs=("input.json",),
        workspace_id=workspace_id,
        reuse_workspace=reuse_workspace,
    )
    context = _context(case, tmp_path, code)
    context.job_dir.mkdir(parents=True)
    context.job_dir.joinpath("input.json").write_text("memo-input")
    _authority(case, payload=expected_output)

    result = ExecutionRuntime(case.repo, _SourceExecutor()).run(case.claimed, context)

    assert result is not None and result.status == "completed"
    assert context.job_dir.joinpath("out.json").read_bytes() == expected_output
    assert _counts(case) == (0, 0)
    return case


def test_absolute_path_override_changes_legacy_output_without_memo_entries(
    job_db: JobQueries, tmp_path: Path
) -> None:
    external = tmp_path / "unkeyed.txt"
    code = (
        "from pathlib import Path\n"
        "def run(ctx):\n"
        f"    value = Path(ctx.artifacts.path('input.json'), {str(external)!r}).read_text()\n"
        "    return ctx.artifacts.path('out.json').write_text(value)\n"
    )
    workspace_id = None
    for payload in (b"external-first", b"external-second"):
        external.write_bytes(payload)
        case = _run_unsupported_path_case(
            job_db,
            tmp_path,
            code,
            payload,
            workspace_id=workspace_id,
            reuse_workspace=workspace_id is not None,
        )
        workspace_id = case.workspace_id


@pytest.mark.parametrize(
    ("imports", "setup", "expression"),
    [
        (
            "from pathlib import Path as P\n",
            "",
            "P(ctx.artifacts.path('input.json'), {external})",
        ),
        (
            "import pathlib as path_alias\n",
            "",
            "path_alias.Path(ctx.artifacts.path('input.json'), {external})",
        ),
        (
            "from pathlib import Path\n",
            "    constructor = Path\n",
            "constructor(ctx.artifacts.path('input.json'), {external})",
        ),
        ("from pathlib import Path\n", "", "Path(ctx.artifacts.path('input.json'), '.')"),
        ("from pathlib import Path\n", "", "Path(ctx.artifacts.path('input.json'), **{})"),
        ("from pathlib import Path\n", "", "Path(ctx.artifacts.path('input.json', **{}))"),
        (
            "from pathlib import Path\n",
            "",
            "Path(ctx.artifacts.path('input.json'), *[{external}])",
        ),
        (
            "from pathlib import Path\n",
            "",
            "Path(ctx.artifacts.path('input.json')).joinpath('.')",
        ),
        ("", "", "(ctx.artifacts.path('input.json') / '.')"),
        (
            "from pathlib import PosixPath\n",
            "",
            "PosixPath(ctx.artifacts.path('input.json'), {external})",
        ),
    ],
    ids=[
        "import-alias-absolute",
        "module-alias-absolute",
        "bound-constructor-absolute",
        "relative-composition",
        "keyword-unpacking",
        "nested-keyword-unpacking",
        "variadic-absolute",
        "joinpath-composition",
        "operator-composition",
        "related-posix-path",
    ],
)
def test_unproven_path_construction_executes_without_storing(
    job_db: JobQueries,
    tmp_path: Path,
    imports: str,
    setup: str,
    expression: str,
) -> None:
    external = tmp_path / "unkeyed.txt"
    external.write_bytes(b"external")
    uses_external = "{external}" in expression
    expression = expression.replace("{external}", repr(str(external)))
    expected = b"external" if uses_external else b"memo-input"
    code = (
        imports
        + "def run(ctx):\n"
        + setup
        + f"    value = {expression}.read_text()\n"
        + "    return ctx.artifacts.path('out.json').write_text(value)\n"
    )

    _run_unsupported_path_case(job_db, tmp_path, code, expected)
