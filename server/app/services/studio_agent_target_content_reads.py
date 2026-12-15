"""Published workflow and skill reads for an authorized explicit target (#1636)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from server.app.auth import skill_access
from server.app.services.input_validation import require_valid_skill_read
from server.app.services.skill_catalog import SkillCatalogService
from server.app.services.studio_agent_target_workflow_reads import StudioAgentTargetWorkflowReads
from server.app.services.studio_agent_tools import StudioAgentToolsService

if TYPE_CHECKING:
    from server.app.jobs import JobQueries
    from server.app.settings import Settings


class StudioAgentTargetContentReads:
    def __init__(self, job_db: JobQueries, settings: Settings) -> None:
        self._job_db = job_db
        self._workflow = StudioAgentToolsService(job_db, settings)
        self._target_workflow = StudioAgentTargetWorkflowReads(job_db)
        self._skills = SkillCatalogService(job_db)
        self._skills_runs_dir = settings.skills_runs_dir

    def get_active_workflow(self, target_workspace_id: str) -> dict[str, Any]:
        return self._target_workflow.get_active_workflow(target_workspace_id)

    @property
    def skill_base_dir(self) -> Path:
        return self._skills.base_dir

    def get_skill(
        self,
        target_workspace_id: str,
        skill_key: str,
        *,
        ref: str | None = None,
        for_edit: bool = False,
    ) -> dict[str, Any]:
        require_valid_skill_read(skill_key, ref)
        skill_access.require_skill_key_in_workspace(self._job_db, skill_key, target_workspace_id)
        return self._skills.detail(
            skill_key,
            ref=ref,
            for_edit=for_edit,
            runs_dir=self._skills_runs_dir,
        )
