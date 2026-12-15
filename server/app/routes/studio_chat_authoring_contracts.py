"""Response contract for full-session Skill version review previews."""

from pydantic import BaseModel, ConfigDict, Field

from server.app.routes.skill_contracts import SkillDetailResponse
from server.app.routes.studio_agent_authoring_action_contracts import StudioAgentAuthoringFile


class StudioAgentSkillVersionPreviewResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill: SkillDetailResponse
    effective_files: list[StudioAgentAuthoringFile]
    synced_paths: list[str] = Field(default_factory=list)
