from __future__ import annotations

import pytest

from server.app.services.node_memo_support import memo_support
from server.app.workflows.schema import WorkflowNode

pytestmark = pytest.mark.no_db


def _node() -> WorkflowNode:
    return WorkflowNode(key="step", label="Step", capability="", memoize=True, outputs=["out.json"])


@pytest.mark.parametrize(
    ("name", "expression"),
    [
        ("abs", "abs(-1)"),
        ("all", "all([True])"),
        ("any", "any([True])"),
        ("bool", "bool(1)"),
        ("dict", "dict()"),
        ("enumerate", "enumerate(['a'])"),
        ("float", "float('1')"),
        ("int", "int('1')"),
        ("isinstance", "isinstance(1, int)"),
        ("len", "len(enumerate(['a']))"),
        ("list", "list([1])"),
        ("max", "max([1])"),
        ("min", "min([1])"),
        ("range", "range(1)"),
        ("round", "round(1.1)"),
        ("sorted", "sorted([1])"),
        ("sum", "sum([1])"),
        ("tuple", "tuple([1])"),
        ("zip", "zip([1])"),
        ("Exception", "Exception('x')"),
        ("TypeError", "TypeError('x')"),
        ("ValueError", "ValueError('x')"),
    ],
)
def test_rebound_pure_builtin_identity_fails_closed(name: str, expression: str) -> None:
    code = f"def run(ctx):\n    {name} = str\n    return {expression}\n"
    assert memo_support(_node(), code).reason == "unsupported_builtin_identity"


@pytest.mark.parametrize(
    "code",
    [
        "def run(ctx):\n    result = len([1])\n    len = str\n    return result\n",
        "def run(ctx, len):\n    return len([1])\n",
        "def len(value):\n    return value\ndef run(ctx):\n    return len([1])\n",
    ],
)
def test_other_builtin_binding_forms_fail_closed(code: str) -> None:
    assert memo_support(_node(), code).reason == "unsupported_builtin_identity"


@pytest.mark.parametrize(
    "expression",
    [
        "abs(-1)",
        "all([True])",
        "any([True])",
        "bool(1)",
        "dict()",
        "list(enumerate(['a']))",
        "float('1')",
        "int('1')",
        "isinstance(1, int)",
        "len([1])",
        "list([1])",
        "max([1])",
        "min([1])",
        "list(range(1))",
        "round(1.1)",
        "sorted([1])",
        "sum([1])",
        "tuple([1])",
        "list(zip([1]))",
        "Exception('x')",
        "TypeError('x')",
        "ValueError('x')",
    ],
)
def test_unshadowed_pure_builtins_are_supported(expression: str) -> None:
    assert memo_support(_node(), f"def run(ctx):\n    return {expression}\n").supported


def test_other_function_local_shadowing_does_not_change_builtin_identity() -> None:
    code = "def helper():\n    len = str\ndef run(ctx):\n    return len([1])\n"
    assert memo_support(_node(), code).supported


def test_import_alias_uses_resolved_identity() -> None:
    code = "from math import sqrt as len\ndef run(ctx):\n    return len(4)\n"
    assert memo_support(_node(), code).supported
