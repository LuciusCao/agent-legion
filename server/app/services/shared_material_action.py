"""Generation-bound shared-material action validation, recovery and execution."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from server.app.services.job_errors import ConflictError
from server.app.services.skill_shared_put import validate_shared_put_payload
from server.app.services.skill_shared_snapshot import shared_materials_snapshot
from server.app.services.skill_shared_store import SHARED_DIR_NAME
from server.app.skills.skill_roots import workspace_skill_dir


class SharedMaterialActions:
    @staticmethod
    def shared_dir(target: str) -> Path:
        return workspace_skill_dir(target) / SHARED_DIR_NAME

    def targets(self, target: str, action: dict[str, Any]) -> list[tuple[str, str]]:
        targets = validate_shared_put_payload(
            self.shared_dir(target),
            [(item["path"], item["content"]) for item in action["files"]],
        )
        return list(targets.items())

    def validate(self, target: str, action: dict[str, Any]) -> None:
        self.targets(target, action)
        _files, current, metadata = shared_materials_snapshot(target)
        if (
            current != action["expected_snapshot_hash"]
            or metadata.generation != action["expected_snapshot_generation"]
        ):
            raise ConflictError("Shared materials changed; reload and retry")
