"""Read-only Skill version preview using the persisted request and save sync plan."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from server.app.services.job_errors import NotFoundError
from server.app.services.skill_shared_sync import plan_shared_sync

if TYPE_CHECKING:
    from server.app.services.studio_agent_cross_workspace_reads import (
        StudioAgentCrossWorkspaceReads,
    )
    from server.app.studio_chat.workspace_access import StudioChatWorkspaceAccess


def preview_skill_version_content(
    reads: StudioAgentCrossWorkspaceReads,
    target_workspace_id: str,
    skill_key: str,
    files: Sequence[tuple[str, str]],
) -> dict[str, Any]:
    skill = reads.get_skill(target_workspace_id, skill_key, for_edit=True)
    plan = plan_shared_sync(reads.skill_base_dir, skill_key, files)
    effective = tuple(files) + plan.files
    return {
        "skill": skill,
        "effective_files": [{"path": path, "content": content} for path, content in effective],
        "synced_paths": [path for path, _content in plan.files],
    }


def preview_skill_version_request(
    access: StudioChatWorkspaceAccess,
    target_workspace_id: str,
    request_id: str,
    user: dict[str, Any],
) -> dict[str, Any]:
    record = access.action_request(request_id, user)["request"]
    action = record["action"]
    if (
        record["target_workspace_id"] != target_workspace_id
        or action["kind"] != "skill_version_save"
    ):
        raise NotFoundError("Action request not found")
    files = [(item["path"], item["content"]) for item in action["files"]]
    return access.authoring_target(target_workspace_id, user).skill_version_preview(
        action["skill_key"], files
    )
