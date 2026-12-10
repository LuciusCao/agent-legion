"""Agent-pool admission gates shared by single and batch claim selection."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from server.app.agent_broker import agent_claim_compatibility
from server.app.agent_broker.agent_material import reject_agent_material


def reject_agent_claim(
    candidate: Mapping[str, Any],
    manifest: Mapping[str, Any],
    view: Any,
    state: Any,
) -> bool:
    if reject_agent_material(manifest, view.protocol_version, state):
        return True
    if view.agent_active >= view.agent_capacity:
        state.skip_reasons["capacity_full"] += 1
        return True
    if candidate["runtime"] not in view.runtimes:
        state.skip_reasons["runtime_mismatch"] += 1
        return True
    if not agent_claim_compatibility.worker_can_run(candidate, manifest, view.models):
        state.skip_reasons["model_mismatch"] += 1
        return True
    return False
