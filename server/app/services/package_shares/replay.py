"""Exact package-share freeze inheritance for isolated quality replay runs."""

from __future__ import annotations

from typing import Any

from server.app.jobs.queries.package_share_run_pins import (
    PACKAGE_SHARE_PINS_KEY,
    package_share_freeze_from_run,
)
from server.app.services.node_profile_pins import PIN_KEY as NODE_PROFILES_PIN_KEY
from server.app.services.skill_commit_pins import PIN_KEY as SKILL_COMMITS_PIN_KEY


def replay_frozen_pins(
    quality_replay: dict[str, Any],
    node_code_versions: dict[str, Any],
    agent_versions: dict[str, Any],
    node_profiles: dict[str, Any],
    skill_commits: dict[str, Any],
) -> dict[str, Any]:
    return {
        "quality_replay": quality_replay,
        "node_code_versions": node_code_versions,
        "agent_versions": agent_versions,
        NODE_PROFILES_PIN_KEY: node_profiles,
        **({SKILL_COMMITS_PIN_KEY: skill_commits} if skill_commits else {}),
    }


def create_replay_run_with_package_freeze(
    job_db: Any,
    *,
    workflow_key: str,
    workspace_id: str,
    original_job: dict[str, Any],
    digest_payload: dict[str, Any],
    frozen_pins: dict[str, Any],
) -> dict[str, Any]:
    original_run = job_db.get_run(str(original_job["run_id"]))
    package_freeze = package_share_freeze_from_run(original_run or {})
    if package_freeze["inputs"]:
        digest_payload["package_share_pins"] = package_freeze["pins_hash"]
        frozen_pins[PACKAGE_SHARE_PINS_KEY] = package_freeze
    result: dict[str, Any] = job_db.create_run(
        workflow_key,
        "quality_replay",
        digest_payload,
        workspace_id,
        frozen_pins=frozen_pins,
    )
    return result
