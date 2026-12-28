from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from server.app.executors.models import ExecutionContext, ExecutionResult
from server.app.executors.runtime import ExecutionRuntime
from server.app.jobs import JobQueries
from server.app.services.node_memo import build_effective_config_document
from server.app.services.node_memo_fingerprint import build_fingerprint
from tests.executors.node_memo_store_helpers import (
    SCHEMA,
    MemoCase,
    _authority,
    _case,
    _counts,
)
from workspace_libs.code_loader import _load_run_from_source
from workspace_libs.node_sdk import NodeContext


class _SourceExecutor:
    def execute(self, context: ExecutionContext) -> ExecutionResult:
        runtime = {
            "node_config": dict(context.node_config),
            "capability": context.capability,
            "inputs": list(context.inputs),
            "expected_outputs": list(context.expected_outputs),
        }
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
    check_counts: bool = True,
) -> tuple[MemoCase, ExecutionResult]:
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
    if check_counts:
        assert _counts(case) == (0, 0)
    return case, result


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
        case, _ = _run_unsupported_path_case(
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


def _result_fingerprint(case: MemoCase, code: str, input_refs: tuple[tuple[str, str], ...]) -> str:
    document = build_effective_config_document(SCHEMA, case.effective_config, {})
    return build_fingerprint(
        workspace_id=case.workspace_id,
        node_key=case.node.key,
        code_hash=hashlib.sha256(code.encode()).hexdigest(),
        input_refs=input_refs,
        effective_config=document,
        declared_inputs=tuple(case.node.inputs),
        expected_outputs=tuple(case.node.outputs),
        capability="",
    ).fingerprint_hash


def _shadowed_path_code(module: str, external: Path) -> str:
    module = module.replace("{import}", "from pathlib import Path\n")
    module = module.replace("{external}", repr(str(external)))
    return (
        module
        + "def run(ctx):\n"
        + "    value = Path(ctx.artifacts.path('input.json')).read_text()\n"
        + "    return ctx.artifacts.path('out.json').write_text(value)\n"
    )


@pytest.mark.parametrize(
    ("module", "uses_external"),
    [
        ("{import}def Path(path):\n    return path / {external}\n", True),
        ("def Path(path):\n    return path / {external}\n{import}", False),
        (
            "{import}def external_path(path):\n    return path / {external}\n"
            "Path = external_path\n",
            True,
        ),
        (
            "{import}def external_path(path):\n    return path / {external}\n"
            "Path: object = external_path\n",
            True,
        ),
        ("{import}Path = lambda path: path / {external}\n", True),
        (
            "{import}class Path:\n    def __new__(cls, path):\n        return path / {external}\n",
            True,
        ),
        (
            "{import}def external_path(path):\n    return path / {external}\n"
            "for Path in [external_path]:\n    pass\n",
            True,
        ),
        (
            "{import}def external_path(path):\n    return path / {external}\n"
            "class Context:\n"
            "    def __enter__(self):\n        return external_path\n"
            "    def __exit__(self, exc_type, exc, tb):\n        return None\n"
            "with Context() as Path:\n    pass\n",
            True,
        ),
        (
            "{import}def external_path(path):\n    return path / {external}\n"
            "(Path := external_path)\n",
            True,
        ),
        (
            "{import}def external_path(path):\n    return path / {external}\n"
            "Path, _ = external_path, None\n",
            True,
        ),
        ("{import}{import}", False),
    ],
    ids=[
        "function-after-import",
        "function-before-import",
        "assignment",
        "annotated-assignment",
        "lambda",
        "class",
        "for-target",
        "with-target",
        "walrus",
        "unpack",
        "re-import",
    ],
)
def test_module_shadowed_path_constructor_never_stores(
    job_db: JobQueries, tmp_path: Path, module: str, uses_external: bool
) -> None:
    external = tmp_path / "unkeyed.txt"
    code = _shadowed_path_code(module, external)
    expected_refs = (("input.json", "sha256:" + hashlib.sha256(b"memo-input").hexdigest()),)
    runs = []
    workspace_id = None
    for payload in (b"external-first", b"external-second"):
        external.write_bytes(payload)
        expected = payload if uses_external else b"memo-input"
        case, result = _run_unsupported_path_case(
            job_db,
            tmp_path,
            code,
            expected,
            workspace_id=workspace_id,
            reuse_workspace=workspace_id is not None,
            check_counts=False,
        )
        runs.append((case, result))
        workspace_id = case.workspace_id

    first_case, first_result = runs[0]
    second_case, second_result = runs[1]
    assert first_result.node_memo_input_refs == second_result.node_memo_input_refs
    assert _result_fingerprint(first_case, code, expected_refs) == _result_fingerprint(
        second_case, code, expected_refs
    )
    assert _counts(second_case) == (0, 0)


def test_function_local_path_shadow_preserves_valid_cross_scope_store(
    job_db: JobQueries, tmp_path: Path
) -> None:
    code = (
        "from pathlib import Path\n"
        "def helper():\n"
        "    Path = str\n"
        "def run(ctx):\n"
        "    value = Path(ctx.artifacts.path('input.json')).read_text()\n"
        "    return Path(ctx.artifacts.path('out.json')).write_text(value)\n"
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


def _runtime_path_code(template: str, external: Path, projection: str = "") -> str:
    projection = projection or "runtime['inputs'][0]"
    body = (
        f"    value = ctx.artifacts.path({projection}).read_text()\n"
        "    return ctx.artifacts.path('out.json').write_text(value)\n"
    )
    return template.replace("{body}", body).replace("{external}", repr(str(external)))


@pytest.mark.parametrize(
    ("template", "uses_external", "projection"),
    [
        (
            "def run(ctx):\n    runtime = {'inputs': [{external}]}\n{body}",
            True,
            "",
        ),
        (
            "def run(ctx):\n    runtime: dict = {'inputs': [{external}]}\n{body}",
            True,
            "",
        ),
        (
            "def run(ctx):\n    runtime = (lambda: {'inputs': [{external}]})()\n{body}",
            True,
            "",
        ),
        (
            "def run(ctx):\n    runtime, _ = {'inputs': [{external}]}, None\n{body}",
            True,
            "",
        ),
        (
            "def run(ctx):\n    (runtime := {'inputs': [{external}]})\n{body}",
            True,
            "",
        ),
        (
            "def run(ctx):\n    for runtime in [{'inputs': [{external}]}]:\n        pass\n{body}",
            True,
            "",
        ),
        (
            "def run(ctx):\n"
            "    class Context:\n"
            "        def __enter__(self):\n            return {'inputs': [{external}]}\n"
            "        def __exit__(self, exc_type, exc, tb):\n            return None\n"
            "    with Context() as runtime:\n        pass\n{body}",
            True,
            "",
        ),
        (
            "def run(ctx):\n    import json as runtime\n"
            "    runtime = {'inputs': [{external}]}\n{body}",
            True,
            "",
        ),
        (
            "def run(ctx):\n    runtime = {'inputs': [{external}]}\n    other = runtime\n{body}",
            True,
            "other['inputs'][0]",
        ),
        (
            "def run(ctx):\n    other = runtime\n{body}",
            False,
            "other['inputs'][0]",
        ),
        (
            "def run(ctx, runtime={'inputs': [{external}]}):\n{body}",
            True,
            "",
        ),
        (
            "def runtime():\n    return None\n"
            "runtime.get = lambda key: {'inputs': [{external}]}[key]\n"
            "def run(ctx):\n{body}",
            False,
            "runtime.get('inputs')[0]",
        ),
        ("runtime = {'inputs': [{external}]}\ndef run(ctx):\n{body}", False, ""),
        (
            "class Meta(type):\n"
            "    def __getitem__(cls, key):\n        return {'inputs': [{external}]}[key]\n"
            "class runtime(metaclass=Meta):\n    pass\n"
            "def run(ctx):\n{body}",
            False,
            "",
        ),
        (
            "import json as runtime\nruntime = {'inputs': [{external}]}\ndef run(ctx):\n{body}",
            False,
            "",
        ),
    ],
    ids=[
        "local-assignment",
        "local-annotated",
        "local-lambda",
        "local-unpack",
        "local-walrus",
        "local-for-target",
        "local-with-target",
        "local-import-binding",
        "bound-alias",
        "unbound-alias",
        "parameter-default",
        "module-function-get",
        "module-assignment",
        "module-class",
        "module-import-binding",
    ],
)
def test_bound_runtime_never_stores_external_architecture_bytes(
    job_db: JobQueries,
    tmp_path: Path,
    template: str,
    uses_external: bool,
    projection: str,
) -> None:
    external = tmp_path / "architecture-budgets.json"
    code = _runtime_path_code(template, external, projection)
    expected_refs = (("input.json", "sha256:" + hashlib.sha256(b"memo-input").hexdigest()),)
    runs = []
    workspace_id = None
    for payload in (b'{"external":"first"}', b'{"external":"second"}'):
        external.write_bytes(payload)
        expected = payload if uses_external else b"memo-input"
        case, result = _run_unsupported_path_case(
            job_db,
            tmp_path,
            code,
            expected,
            workspace_id=workspace_id,
            reuse_workspace=workspace_id is not None,
            check_counts=False,
        )
        runs.append((case, result))
        workspace_id = case.workspace_id

    first_case, first_result = runs[0]
    second_case, second_result = runs[1]
    assert first_result.node_memo_input_refs == second_result.node_memo_input_refs
    assert _result_fingerprint(first_case, code, expected_refs) == _result_fingerprint(
        second_case, code, expected_refs
    )
    assert _counts(second_case) == (0, 0)


def test_unbound_runtime_declarations_store_with_helper_local_shadow(
    job_db: JobQueries, tmp_path: Path
) -> None:
    code = (
        "def helper():\n"
        "    runtime = {'inputs': ['/tmp/architecture-budgets.json']}\n"
        "def run(ctx):\n"
        "    value = ctx.artifacts.path(runtime['inputs'][0]).read_text()\n"
        "    return ctx.artifacts.path(runtime['expected_outputs'][0]).write_text(value)\n"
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
