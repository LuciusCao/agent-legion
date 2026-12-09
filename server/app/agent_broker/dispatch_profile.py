"""Request-row profile columns for Agent dispatch (#933, schema v92).

Split from ``dispatch`` (file budget). Legacy (Agent-definition) rows leave
the columns NULL, so they differ from their pre-P2 shape only by the
defaulted ``profile_source``; self-contained node rows carry the frozen
runtime / requires_labels the claim reads instead of joining
``versioned_entities``.
"""

from __future__ import annotations

from typing import Any

from server.app.agent_catalog import AgentDefinition
from server.app.services.agent_node_profile_types import PROFILE_SOURCE_NODE
from server.app.services.node_profile_pins import MANIFEST_KEY as NODE_PROFILE_PIN_MANIFEST_KEY
from server.app.services.runtime_reserved_config import TIMEOUT_BASE_MANIFEST_KEY


def apply_manifest_pins(
    manifest: dict[str, Any],
    pinned_agent_version: int | None,
    node_profile_pin: Any,
    timeout_base: dict[str, Any] | None,
) -> None:
    if pinned_agent_version is not None:
        manifest["agent_version"] = pinned_agent_version
    if node_profile_pin is not None:
        manifest[NODE_PROFILE_PIN_MANIFEST_KEY] = dict(node_profile_pin)
    if timeout_base:
        manifest[TIMEOUT_BASE_MANIFEST_KEY] = timeout_base


def profile_row_fields(profile_source: str, definition: AgentDefinition) -> dict[str, Any]:
    """``AgentExecutionRequest`` keyword fields for *profile_source*."""
    if profile_source != PROFILE_SOURCE_NODE:
        return {}
    return {
        "profile_source": PROFILE_SOURCE_NODE,
        "runtime": definition.runtime,
        "requires_labels": dict(definition.requires_labels),
    }
