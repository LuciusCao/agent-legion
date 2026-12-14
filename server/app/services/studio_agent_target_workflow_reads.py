"""Sanitized reads of stored target revisions, including historical secret shapes."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from server.app.services.job_errors import NotFoundError
from server.app.services.node_secrets import mask_node_config_secrets
from server.app.workflows.definition import workflow_definition_from_dict
from server.app.workflows.revision_echo import definition_to_yaml
from server.app.workflows.revision_format import workflow_definition_to_response_payload

if TYPE_CHECKING:
    from server.app.jobs import JobQueries


def _mask_private_references(value: Any) -> Any:
    if isinstance(value, dict):
        if "secret_ref" in value:
            return {"secret_set": bool(value["secret_ref"])}
        return {key: _mask_private_references(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_mask_private_references(item) for item in value]
    return value


def _sanitize_stored_node(raw_node: dict[str, Any]) -> None:
    schema = raw_node.get("config_schema") or {}
    for prop in schema.get("properties", {}).values():
        if prop.get("secret") or prop.get("secret_ref"):
            prop.pop("default", None)
            prop.pop("enum", None)
    config = raw_node.get("config") or {}
    masked = mask_node_config_secrets({"node": config}, {"node": schema})["node"]
    if masked or "config" in raw_node:
        raw_node["config"] = _mask_private_references(masked)


class StudioAgentTargetWorkflowReads:
    def __init__(self, job_db: JobQueries) -> None:
        self._job_db = job_db

    def get_active_workflow(self, target_workspace_id: str) -> dict[str, Any]:
        if self._job_db.get_workspace(target_workspace_id) is None:
            raise NotFoundError("Workspace not found")
        revision = self._job_db.get_active_workflow_revision(
            target_workspace_id, target_workspace_id
        )
        if revision is None:
            return {
                "state": "empty",
                "revision": None,
                "workflow": None,
                "definition_yaml": None,
            }
        document = json.loads(str(revision["definition_json"]))
        for raw_node in document["nodes"].values():
            _sanitize_stored_node(raw_node)
        definition = workflow_definition_from_dict(document)
        workflow = workflow_definition_to_response_payload(definition)
        for node in workflow["nodes"]:
            node["config_schema"] = definition.nodes[node["key"]].config_schema
        return {
            "state": "active",
            "revision": revision,
            "workflow": workflow,
            "definition_yaml": definition_to_yaml(definition),
        }
