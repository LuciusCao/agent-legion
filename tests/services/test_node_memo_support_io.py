from __future__ import annotations

import pytest

from server.app.services.node_memo_support import memo_support
from server.app.workflows.schema import WorkflowNode

pytestmark = pytest.mark.no_db


def _node(inputs: tuple[str, ...] = ("input.json",)) -> WorkflowNode:
    return WorkflowNode(
        key="step",
        label="Step",
        capability="",
        memoize=True,
        inputs=list(inputs),
        outputs=["out.json"],
    )


def _code(expression: str) -> str:
    return (
        "from pathlib import Path\n"
        "import pathlib\n"
        "import pathlib as path_alias\n"
        "def run(ctx):\n"
        f"    value = {expression}\n"
        "    return ctx.artifacts.write_text('out.json', 'done')\n"
    )


@pytest.mark.parametrize(
    "expression",
    [
        "ctx.artifacts.read_text('out.json')",
        "ctx.artifacts.path('out.json').read_text()",
        "ctx.artifacts.path('out.json').read_bytes()",
        "Path(ctx.artifacts.path('out.json')).read_text()",
        "pathlib.Path(ctx.artifacts.path('out.json')).read_bytes()",
        "path_alias.Path(ctx.artifacts.path('out.json')).read_text()",
        "ctx.artifacts.path('out.json').open('r')",
        "Path(ctx.artifacts.path('out.json')).open('rb')",
        "ctx.artifacts.path('out.json').read()",
        "ctx.artifacts.path('out.json').stat()",
        "ctx.artifacts.path('out.json').lstat()",
        "ctx.artifacts.path('out.json').exists()",
        "ctx.artifacts.path('out.json').is_file()",
        "ctx.artifacts.path('out.json').is_dir()",
        "list(ctx.artifacts.path('out.json').iterdir())",
        "list(ctx.artifacts.path('out.json').glob('*'))",
        "list(ctx.artifacts.path('out.json').rglob('*'))",
        "ctx.artifacts.path('out.json').readlink()",
    ],
)
def test_output_path_observation_is_unsupported(expression: str) -> None:
    assert not memo_support(_node(), _code(expression)).supported


def test_output_path_observation_through_ctx_and_name_aliases_is_unsupported() -> None:
    code = (
        "def run(ctx):\n"
        "    context = ctx\n"
        "    name = 'out.json'\n"
        "    value = context.artifacts.path(name).read_text()\n"
        "    return ctx.artifacts.write_text('out.json', value)\n"
    )
    assert not memo_support(_node(), code).supported


def test_output_path_observation_through_runtime_output_name_is_unsupported() -> None:
    expression = "ctx.artifacts.path(runtime['expected_outputs'][0]).read_text()"
    assert not memo_support(_node(), _code(expression)).supported


def test_output_path_observation_through_artifact_method_alias_is_unsupported() -> None:
    code = (
        "def run(ctx):\n"
        "    artifact_path = getattr(ctx.artifacts, 'path')\n"
        "    value = artifact_path('out.json').read_text()\n"
        "    return ctx.artifacts.write_text('out.json', value)\n"
    )
    assert not memo_support(_node(), code).supported


@pytest.mark.parametrize(
    "expression",
    [
        "ctx.artifacts.path('input.json').read_text()",
        "ctx.artifacts.path('input.json').read_bytes()",
        "Path(ctx.artifacts.path('input.json')).read_text()",
        "pathlib.Path(ctx.artifacts.path('input.json')).read_bytes()",
        "path_alias.Path(ctx.artifacts.path('input.json')).read_text()",
    ],
)
def test_declared_input_path_reads_remain_supported(expression: str) -> None:
    assert memo_support(_node(), _code(expression)).supported


@pytest.mark.parametrize(
    "expression",
    [
        "ctx.artifacts.path('out.json').write_text('done')",
        "Path(ctx.artifacts.path('out.json')).write_text('done')",
        "pathlib.Path(ctx.artifacts.path('out.json')).write_bytes(b'done')",
    ],
)
def test_declared_output_path_writes_remain_supported(expression: str) -> None:
    code = f"from pathlib import Path\nimport pathlib\ndef run(ctx):\n    return {expression}\n"
    assert memo_support(_node(), code).supported
