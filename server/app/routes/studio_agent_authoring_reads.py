"""Read-side base discovery for explicit-target authoring actions (#1636)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from server.app.jobs import JobQueries
from server.app.routes.studio_agent_cross_workspace_tools import (
    require_studio_agent_target_workspace,
)
from server.app.routes.studio_agent_draft_tools import (
    StudioAgentWorkflowDraftResponse,
    _draft_response,
)
from server.app.routes.studio_agent_shared_contracts import SharedMaterialFile
from server.app.services.skill_shared_snapshot import shared_materials_snapshot
from server.app.services.skill_shared_store import MAP_PATH
from server.app.services.studio_agent_target_draft_reads import (
    get_target_workflow_draft as read_target_workflow_draft,
)
from server.app.settings import Settings


class StudioAgentTargetSharedMaterialsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: str
    map: dict[str, Any] | None = None
    files: list[SharedMaterialFile] = Field(default_factory=list)
    snapshot_hash: str
    snapshot_generation: int = Field(ge=0)


def create_studio_agent_authoring_reads_router(job_db: JobQueries, settings: Settings) -> APIRouter:
    del settings
    router = APIRouter(dependencies=[Depends(require_studio_agent_target_workspace)])

    @router.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/workflow/draft",
        response_model=StudioAgentWorkflowDraftResponse,
    )
    def get_target_workflow_draft(target_workspace_id: str) -> StudioAgentWorkflowDraftResponse:
        return _draft_response(read_target_workflow_draft(job_db, target_workspace_id))

    @router.get(
        "/studio-agent/tools/target-workspaces/{target_workspace_id}/skills-shared",
        response_model=StudioAgentTargetSharedMaterialsResponse,
    )
    def get_target_shared_materials(
        target_workspace_id: str,
    ) -> StudioAgentTargetSharedMaterialsResponse:
        files, digest, metadata = shared_materials_snapshot(target_workspace_id)
        map_file = next((item for item in files if item["path"] == MAP_PATH), None)
        return StudioAgentTargetSharedMaterialsResponse(
            workspace_id=target_workspace_id,
            map=json.loads(map_file["content"]) if map_file is not None else None,
            files=[SharedMaterialFile(**item) for item in files],
            snapshot_hash=digest,
            snapshot_generation=metadata.generation,
        )

    return router
