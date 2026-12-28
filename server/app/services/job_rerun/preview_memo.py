"""Public memoize eligibility derived from the actual rerun reset closure."""

from __future__ import annotations

from typing import Any

from server.app.services.job_queries_node_memo import memoized_code_declaration
from server.app.services.job_reset_closure import rerun_reset_closure


def memoize_eligible_node_keys(definition: Any, targets: list[str]) -> list[str]:
    eligible: set[str] = set()
    for target in targets:
        for node_key in rerun_reset_closure(definition, {target}):
            if memoized_code_declaration(definition.nodes[node_key]):
                eligible.add(node_key)
    return sorted(eligible)
