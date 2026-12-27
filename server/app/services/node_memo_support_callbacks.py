"""Signature-level proof for callback-taking computation."""

from __future__ import annotations

import ast


def _key_signature(item: ast.Call, method: str, aliases: dict[str, str], shadowed: set[str]) -> str:
    if method == "sorted" and len(item.args) != 1:
        return "unsupported_call"
    if method in {"min", "max"} and not item.args:
        return "unsupported_call"
    keys = [keyword for keyword in item.keywords if keyword.arg == "key"]
    if len(keys) > 1 or any(keyword.arg is None for keyword in item.keywords):
        return "unsupported_callback"
    if not keys:
        return ""
    key = keys[0].value
    if isinstance(key, ast.Constant) and key.value is None:
        return ""
    if (
        isinstance(key, ast.Name)
        and key.id == "len"
        and key.id not in aliases
        and key.id not in shadowed
    ):
        return ""
    return "unsupported_callback"


def _substitution_signature(item: ast.Call) -> str:
    positional = item.args[1] if len(item.args) >= 2 else None
    keyword = next((keyword for keyword in item.keywords if keyword.arg == "repl"), None)
    if positional is not None and keyword is not None:
        return "unsupported_callback"
    replacement = positional or (keyword.value if keyword is not None else None)
    if replacement is None:
        return "unsupported_call"
    if isinstance(replacement, ast.Constant) and isinstance(replacement.value, (str, bytes)):
        return ""
    return "unsupported_callback"


def callback_call_reason(
    item: ast.Call, method: str, aliases: dict[str, str], shadowed: set[str]
) -> str | None:
    if method in {"sorted", "min", "max"}:
        return _key_signature(item, method, aliases, shadowed)
    if method in {"re.sub", "re.subn"}:
        return _substitution_signature(item)
    if method in {"filter", "map", "reduce", "functools.reduce"}:
        return "unsupported_callback"
    return None
