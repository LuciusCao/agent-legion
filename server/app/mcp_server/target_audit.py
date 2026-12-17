"""Credential-free, request-local audit for explicit-target MCP tools."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, MutableMapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from server.app.mcp_server.cross_workspace_authoring_tool_names import (
    TARGET_AUTHORING_READ_TOOL_NAMES,
    TARGET_AUTHORING_REQUEST_TOOL_NAMES,
)
from server.app.services.input_validation import is_utf8_encodable

logger = logging.getLogger("agent_legion.studio_agent_target_audit")


def _names(value: str) -> frozenset[str]:
    return frozenset(value.split())  # noqa: SIM905


_TARGET_READ_TOOL_NAMES = _names(
    """get_target_active_workflow get_target_skill get_target_node_code list_target_jobs get_target_job_detail
    get_target_node_logs read_target_artifact compare_target_jobs get_target_release_manifest list_target_release_manifest_revisions
    list_target_release_packages get_target_release_package list_target_release_package_jobs list_target_release_package_items preview_target_run_expansion get_target_job_input_sources get_target_action_request"""
).union(TARGET_AUTHORING_READ_TOOL_NAMES)
_TARGET_REQUEST_TOOL_NAMES = _names(
    """request_release_manifest_update request_release_package_create request_package_share
    request_run_create request_run_expansion_resume request_node_code_publish"""
).union(TARGET_AUTHORING_REQUEST_TOOL_NAMES)
_TARGET_TOOL_NAMES = _TARGET_READ_TOOL_NAMES | _TARGET_REQUEST_TOOL_NAMES
_HOME_TOOL_NAMES = _names(
    """get_authoring_guide get_studio_context save_node_code_draft get_node_code get_skill validate_skill
    save_skill_version create_skill get_shared_materials save_shared_materials sync_shared_materials
    get_node_prompt save_node_prompt get_active_workflow validate_workflow compare_workflow
    request_workflow_publish get_publish_request_status get_workflow_draft save_workflow_draft
    get_preview_guide get_preview_context get_preview_panel save_preview_panel_draft get_agent_definitions
    get_runtime_models get_agent_runtimes get_job_context get_job_detail get_node_logs read_artifact
    list_jobs compare_jobs list_accessible_workspaces"""
)
_MEMBER_AUTHORING_TOOLS = _names(
    """save_node_code_draft save_skill_version create_skill save_shared_materials sync_shared_materials
    save_node_prompt request_workflow_publish save_workflow_draft save_preview_panel_draft"""
)


@dataclass
class _TargetAudit:
    initiating_user_id: str
    home_workspace_id: str | None
    target_workspace_id: str | None
    operation: str
    result: str = "not_called"
    status: int | str = "not_called"


_CURRENT: ContextVar[_TargetAudit | None] = ContextVar("studio_agent_target_audit", default=None)
_SCOPE_KEY = "studio_agent_target_audit"


def _identifier(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


@contextmanager
def target_audit_scope(
    *,
    initiating_user_id: object,
    home_workspace_id: object,
    target_workspace_id: object,
    operation: str,
    scope: MutableMapping[str, object] | None = None,
    target_is_valid: bool = True,
) -> Iterator[bool]:
    user_id = _identifier(initiating_user_id)
    audit = _TargetAudit(
        initiating_user_id=user_id or "",
        home_workspace_id=_identifier(home_workspace_id),
        target_workspace_id=_identifier(target_workspace_id),
        operation=operation,
    )
    if scope is not None:
        state = scope.setdefault("state", {})
        if isinstance(state, dict):
            state[_SCOPE_KEY] = audit
    token = _CURRENT.set(audit)
    try:
        yield target_is_valid
    finally:
        _CURRENT.reset(token)
        event = {
            "initiating_user_id": audit.initiating_user_id,
            "home_workspace_id": audit.home_workspace_id,
            "target_workspace_id": audit.target_workspace_id,
            "operation": audit.operation,
            "result": audit.result,
            "status": audit.status,
        }
        serialized = json.dumps(event, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        logger.info("studio_agent_target_access %s", serialized, extra={"target_audit": event})


def target_request_audit(
    payload: Any, user: dict[str, Any], scope: MutableMapping[str, object]
) -> AbstractContextManager[bool | None]:
    if not isinstance(payload, dict) or payload.get("method") != "tools/call":
        return nullcontext()
    params = payload.get("params")
    if not isinstance(params, dict):
        return nullcontext()
    name = params.get("name")
    if not isinstance(name, str) or name not in _TARGET_TOOL_NAMES:
        return nullcontext()
    arguments = params.get("arguments")
    candidate = arguments.get("target_workspace_id") if isinstance(arguments, dict) else None
    target_is_valid = not isinstance(candidate, str) or is_utf8_encodable(candidate)
    target = (
        candidate if target_is_valid and isinstance(candidate, str) and candidate.strip() else None
    )
    return target_audit_scope(
        initiating_user_id=user.get("id"),
        home_workspace_id=user.get("scoped_workspace_id"),
        target_workspace_id=target,
        operation=str(name),
        scope=scope,
        target_is_valid=target_is_valid,
    )


def activate_target_audit(scope: MutableMapping[str, object]) -> None:
    state = scope.get("state")
    audit = state.get(_SCOPE_KEY) if isinstance(state, dict) else None
    _CURRENT.set(audit if isinstance(audit, _TargetAudit) else None)


def record_target_home(home_workspace_id: object) -> None:
    audit = _CURRENT.get()
    if audit is not None:
        audit.home_workspace_id = _identifier(home_workspace_id)


def record_target_denied(status: int) -> None:
    audit = _CURRENT.get()
    if audit is not None and audit.result == "not_called":
        audit.result = "denied"
        audit.status = status


def record_target_rest_result(status: int) -> None:
    audit = _CURRENT.get()
    if audit is not None and audit.result == "not_called":
        audit.result = "success" if 200 <= status < 300 else "http_error"
        audit.status = status


def record_target_request_failed() -> None:
    audit = _CURRENT.get()
    if audit is not None and audit.result == "not_called":
        audit.result = "request_failed"
        audit.status = "network_error"
