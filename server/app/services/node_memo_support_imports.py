"""Import allowlist and alias binding proof."""

from __future__ import annotations

import ast

_BANNED_IMPORTS = frozenset(
    {
        "random",
        "time",
        "datetime",
        "uuid",
        "secrets",
        "subprocess",
        "socket",
        "importlib",
        "tempfile",
        "platform",
    }
)
_ALLOWED_IMPORTS = frozenset(
    {
        "__future__",
        "json",
        "math",
        "re",
        "requests",
        "httpx",
        "urllib",
        "os",
        "pathlib",
        "workspace_libs",
    }
)
PURE_MODULE_ROOTS = frozenset({"json", "math", "re"})
PURE_MODULE_FUNCTIONS = frozenset(
    {
        "json.JSONEncoder",
        "json.dumps",
        "json.loads",
        "math.sqrt",
        "re.compile",
        "re.escape",
        "re.findall",
        "re.finditer",
        "re.fullmatch",
        "re.match",
        "re.search",
        "re.split",
        "re.sub",
        "re.subn",
    }
)
PURE_MODULE_ATTRIBUTES = PURE_MODULE_FUNCTIONS | frozenset({"math.pi", "re.IGNORECASE"})


def import_bindings_reason(
    item: ast.Import | ast.ImportFrom, aliases: dict[str, str], bound: set[str]
) -> str:
    if isinstance(item, ast.Import):
        names = ((alias.name, alias.name, alias.asname) for alias in item.names)
    else:
        root = (item.module or "").partition(".")[0]
        if root in _BANNED_IMPORTS:
            return "nondeterministic_import"
        names = ((f"{item.module}.{alias.name}", alias.name, alias.asname) for alias in item.names)
    for full_name, short_name, asname in names:
        root = full_name.partition(".")[0]
        if root in _BANNED_IMPORTS:
            return "nondeterministic_import"
        if root not in _ALLOWED_IMPORTS:
            return "unsupported_import"
        local = asname or (
            short_name.partition(".")[0] if isinstance(item, ast.Import) else short_name
        )
        if local in bound:
            return "unsupported_rebinding"
        bound.add(local)
        aliases[local] = (
            full_name if asname or not isinstance(item, ast.Import) else full_name.partition(".")[0]
        )
    return ""
