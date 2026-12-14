"""Published workflow and skill reads for an authorized explicit target (#1636)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import yaml

from server.app.auth import skill_access
from server.app.services.node_secrets import mask_node_config_secrets
from server.app.services.skill_catalog import SkillCatalogService
from server.app.services.studio_agent_tools import StudioAgentToolsService

if TYPE_CHECKING:
    from server.app.jobs import JobQueries
    from server.app.settings import Settings


def _mask_private_references(value: Any) -> Any:
    if isinstance(value, dict):
        if "secret_ref" in value:
            return {"secret_set": bool(value["secret_ref"])}
        return {key: _mask_private_references(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_mask_private_references(item) for item in value]
    return value


def _sanitized_node_content(raw_node: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    schema = raw_node.get("config_schema") or {}
    for prop in schema.get("properties", {}).values():
        if prop.get("secret") or prop.get("secret_ref"):
            prop.pop("default", None)
            prop.pop("enum", None)
    config = raw_node.get("config") or {}
    masked = mask_node_config_secrets({"node": config}, {"node": schema})["node"]
    return _mask_private_references(masked), schema


class StudioAgentTargetContentReads:
    def __init__(self, job_db: JobQueries, settings: Settings) -> None:
        self._job_db = job_db
        self._workflow = StudioAgentToolsService(job_db, settings)
        self._skills = SkillCatalogService(job_db)

    def get_active_workflow(self, target_workspace_id: str) -> dict[str, Any]:
        payload = self._workflow.get_active_revision(target_workspace_id)
        result = {
            "state": payload["state"],
            "revision": payload.get("revision"),
            "workflow": payload.get("workflow"),
            "definition_yaml": None,
        }
        if payload["state"] != "active":
            return result
        raw_definition = yaml.safe_load(str(payload["definition_yaml"]))
        raw_nodes = raw_definition["nodes"]
        for node in result["workflow"]["nodes"]:
            raw_node = raw_nodes[node["key"]]
            config, schema = _sanitized_node_content(raw_node)
            if config or "config" in raw_node:
                raw_node["config"] = config
            node["config"] = config
            node["config_schema"] = schema
        result["definition_yaml"] = yaml.safe_dump(
            raw_definition, allow_unicode=True, sort_keys=False
        )
        return result

    def get_skill(
        self, target_workspace_id: str, skill_key: str, *, ref: str | None = None
    ) -> dict[str, Any]:
        skill_access.require_skill_key_in_workspace(self._job_db, skill_key, target_workspace_id)
        return self._skills.detail(skill_key, ref=ref)
