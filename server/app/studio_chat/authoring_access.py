"""Authorized full-session reads behind target-authoring suggestion cards."""

from __future__ import annotations

import json
from typing import Any

from server.app.services.skill_shared_snapshot import shared_materials_snapshot
from server.app.services.skill_shared_store import MAP_PATH
from server.app.services.studio_agent_cross_workspace_reads import (
    StudioAgentCrossWorkspaceReads,
)
from server.app.services.studio_agent_target_draft_reads import (
    get_target_workflow_draft,
)
from server.app.studio_chat.skill_version_preview import preview_skill_version_content


class StudioChatTargetAuthoringReads:
    def __init__(self, target: str, job_db: Any, reads: StudioAgentCrossWorkspaceReads) -> None:
        self._target = target
        self._job_db = job_db
        self._reads = reads

    def workflow_draft(self) -> dict[str, Any]:
        return get_target_workflow_draft(self._job_db, self._target)

    def node_code(self, node_key: str) -> dict[str, Any]:
        return self._reads.get_node_code(self._target, node_key)

    def skill(self, skill_key: str) -> dict[str, Any]:
        return self._reads.get_skill(self._target, skill_key, for_edit=True)

    def skill_version_preview(self, skill_key: str, files: list[tuple[str, str]]) -> dict[str, Any]:
        return preview_skill_version_content(self._reads, self._target, skill_key, files)

    def shared_materials(self) -> dict[str, Any]:
        files, digest, metadata = shared_materials_snapshot(self._target)
        map_file = next((item for item in files if item["path"] == MAP_PATH), None)
        return {
            "workspace_id": self._target,
            "map": json.loads(map_file["content"]) if map_file is not None else None,
            "files": files,
            "snapshot_hash": digest,
            "snapshot_generation": metadata.generation,
        }
