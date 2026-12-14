"""Secret-safe unpublished draft reads for an authorized target (#1636)."""

from __future__ import annotations

from typing import Any

import yaml

from server.app.jobs import JobQueries
from server.app.services.job_errors import InvalidOperationError
from server.app.services.studio_agent_target_workflow_reads import _sanitize_stored_node
from server.app.services.workflow_draft_store import get_workflow_draft_state
from server.app.workflows.definition import workflow_definition_from_dict
from server.app.workflows.revision_echo import definition_to_yaml


def get_target_workflow_draft(job_db: JobQueries, target: str) -> dict[str, Any]:
    state = get_workflow_draft_state(job_db, target)
    raw = state["definition_yaml"]
    if raw is None:
        return state
    try:
        document = yaml.safe_load(str(raw))
        if not isinstance(document, dict) or not isinstance(document.get("nodes"), dict):
            raise ValueError("draft has no node mapping")
        for node in document["nodes"].values():
            if not isinstance(node, dict):
                raise ValueError("draft node is not a mapping")
            _sanitize_stored_node(node)
        definition = workflow_definition_from_dict(document)
        state["definition_yaml"] = definition_to_yaml(definition)
    except (TypeError, ValueError, RecursionError, yaml.YAMLError):
        raise InvalidOperationError("Workflow draft cannot be safely read") from None
    return state
