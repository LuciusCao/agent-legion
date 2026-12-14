"""Domain composition for confirmed explicit-target authoring actions (#1636).

Scoped request creation reaches only the read/validation methods. The execute
method is called by the full-session action state machine after its accepting
marker; every write stays in the resource's existing service and CAS domain.
"""

from __future__ import annotations

import json
from typing import Any

from server.app.auth.skill_access import require_skill_writable_in_workspace
from server.app.services.input_validation import has_control_characters
from server.app.services.job_errors import (
    ConflictError,
    InvalidOperationError,
    NotFoundError,
    RetiredWorkflowExecutionError,
)
from server.app.services.node_code_action_save import StudioAgentNodeCodeVersions
from server.app.services.node_code_validation import code_hash, validate_node_code
from server.app.services.node_prompt_preview import preview_node_prompt, save_node_prompt
from server.app.services.shared_material_action import SharedMaterialActions
from server.app.services.skill_action_versions import StudioAgentSkillVersions
from server.app.services.skill_editing import SkillFileWrite
from server.app.services.skill_repo_edit import SkillEditValidationError
from server.app.services.skill_shared_snapshot import (
    shared_materials_hash,
    shared_materials_snapshot,
)
from server.app.services.skill_shared_swap import write_shared_materials
from server.app.services.studio_agent_node_codes import StudioAgentNodeCodeTools
from server.app.services.workflow_draft_cas import save_workflow_draft_if_unchanged
from server.app.services.workflow_draft_store import get_workflow_draft_state
from server.app.services.workflow_drafts import workflow_definition_from_stored_yaml_string
from server.app.workflows.definition import reject_retired_workflow_execution_yaml


def _contains_nul(value: Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, list):
        return any(_contains_nul(item) for item in value)
    if isinstance(value, dict):
        return any(_contains_nul(item) for item in value.values())
    return False


class AuthoringExecutionConflictError(ConflictError):
    """A domain CAS rejected before applying any part of the authoring write."""


class AuthoringExecutionValidationError(SkillEditValidationError):
    """Validation rejected the write or the existing service rolled it back."""


AUTHORING_PRE_EFFECT_ERRORS = (
    AuthoringExecutionConflictError,
    AuthoringExecutionValidationError,
    RetiredWorkflowExecutionError,
)


AUTHORING_ACTION_KINDS = frozenset(
    {
        "workflow_draft_save",
        "node_code_draft_save",
        "node_prompt_save",
        "skill_version_save",
        "shared_materials_save",
    }
)


class StudioAgentAuthoringRequests:
    def __init__(self, job_db: Any, settings: Any) -> None:
        self._job_db = job_db
        self._settings = settings
        workflow_settings = settings.executor_runtime.workflows
        self._node_codes = StudioAgentNodeCodeVersions(
            job_db, workflow_settings.custom_nodes_enabled, workflow_settings.node_code_max_bytes
        )
        self._node_reads = StudioAgentNodeCodeTools(job_db, settings)
        self._skills = StudioAgentSkillVersions(runs_dir=settings.skills_runs_dir)
        self._shared = SharedMaterialActions()

    @staticmethod
    def _accepting(row: dict[str, Any]) -> bool:
        try:
            result = json.loads(str(row["result_json"] or "{}"))
        except (TypeError, json.JSONDecodeError):
            raise ConflictError("Action request acceptance integrity check failed") from None
        return isinstance(result, dict) and result.get("accepting") is True

    @staticmethod
    def _created_by(row: dict[str, Any]) -> str:
        return f"user:{row['confirmed_by']}:studio-agent-action:{row['id']}"

    @staticmethod
    def _workflow_result(state: dict[str, Any]) -> dict[str, Any]:
        return {
            "workflow_generation": int(state["generation"]),
            "workflow_definition_hash": state.get("definition_hash"),
        }

    def _draft_at_base(self, target: str, action: dict[str, Any]) -> dict[str, Any]:
        state = get_workflow_draft_state(self._job_db, target)
        if int(state["generation"]) != int(action["expected_base_generation"]):
            raise ConflictError("Workflow draft base generation changed; reload and retry")
        return state

    def _code_state(self, target: str, action: dict[str, Any]) -> dict[str, Any]:
        return self._node_reads.get_state(target, target, str(action["node_key"]))

    def _check_code_base(self, target: str, action: dict[str, Any]) -> None:
        state = self._code_state(target, action)
        if state.get("draft_code_hash") != action.get("expected_draft_hash"):
            raise ConflictError("Node code draft hash changed; reload and retry")

    def validate_request(self, target: str, action: dict[str, Any]) -> None:
        if _contains_nul(action):
            raise InvalidOperationError("Authoring action contains a NUL character")
        for field in ("node_key", "skill_key", "new_tag"):
            value = action.get(field)
            if value is not None and has_control_characters(value):
                raise NotFoundError("Authoring target not found")
        kind = action["kind"]
        if kind == "workflow_draft_save":
            reject_retired_workflow_execution_yaml(action["definition_yaml"])
            self._draft_at_base(target, action)
        elif kind == "node_code_draft_save":
            self._check_code_base(target, action)
            validate_node_code(
                action["code"], self._settings.executor_runtime.workflows.node_code_max_bytes
            )
        elif kind == "node_prompt_save":
            state = self._draft_at_base(target, action)
            preview_node_prompt(self._job_db, target, action["node_key"], state["definition_yaml"])
        elif kind == "skill_version_save":
            require_skill_writable_in_workspace(self._job_db, action["skill_key"], target)
            self._skills.preflight_version(
                action["skill_key"], action["new_tag"], action["expected_head"]
            )
        elif kind == "shared_materials_save":
            self._shared.validate(target, action)

    def preflight(self, row: dict[str, Any], action: dict[str, Any]) -> None:
        self.validate_request(str(row["target_workspace_id"]), action)

    def _recover_workflow(
        self, target: str, action: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, bool]:
        reject_retired_workflow_execution_yaml(action["definition_yaml"])
        state = get_workflow_draft_state(self._job_db, target)
        base = int(action["expected_base_generation"])
        generation = int(state["generation"])
        if generation == base:
            return None, False
        if generation == base + 1 and state["definition_yaml"] == action["definition_yaml"]:
            return self._workflow_result(state), True
        raise ConflictError("Workflow draft action outcome is uncertain; recovery is required")

    def _recover_prompt(
        self, target: str, action: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, bool]:
        state = get_workflow_draft_state(self._job_db, target)
        base = int(action["expected_base_generation"])
        generation = int(state["generation"])
        if generation == base:
            return None, False
        if generation == base + 1 and state["definition_yaml"] is not None:
            try:
                definition = workflow_definition_from_stored_yaml_string(
                    str(state["definition_yaml"])
                )
                node = definition.nodes.get(str(action["node_key"]))
            except (TypeError, ValueError, RecursionError):
                node = None
            if node is not None:
                mode_matches = (
                    action.get("prompt_mode") is None
                    or (node.execution.prompt_mode or "append") == action["prompt_mode"]
                )
                if node.execution.prompt == action["prompt"] and mode_matches:
                    return self._workflow_result(state) | {"node_key": action["node_key"]}, True
        raise ConflictError("Node prompt action outcome is uncertain; recovery is required")

    def _recover_code(
        self, row: dict[str, Any], action: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, bool]:
        acceptance = self._job_db.get_studio_agent_node_code_acceptance(str(row["id"]))
        if acceptance is not None:
            try:
                result = json.loads(str(acceptance["result_json"]))
            except (TypeError, json.JSONDecodeError):
                result = None
            if (
                not isinstance(result, dict)
                or not isinstance(result.get("node_code_version"), int)
                or result.get("node_code_hash") != code_hash(action["code"])
            ):
                raise ConflictError("Node code acceptance integrity check failed")
            return {
                "node_key": action["node_key"],
                "node_code_version": result["node_code_version"],
                "node_code_hash": result["node_code_hash"],
                "node_code_previous_hash": action.get("expected_draft_hash"),
            }, True
        state = self._code_state(str(row["target_workspace_id"]), action)
        if state.get("draft_code_hash") == action.get("expected_draft_hash"):
            return None, False
        raise ConflictError("Node code action outcome is uncertain; recovery is required")

    def _recover_skill(
        self, row: dict[str, Any], action: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, bool]:
        recovery = self._skills.recover_action_version(
            action["skill_key"], action["new_tag"], action["expected_head"], str(row["id"])
        )
        if recovery["commit"] is not None:
            return {
                "skill_key": action["skill_key"],
                "skill_tag": action["new_tag"],
                "skill_commit": recovery["commit"],
                "skill_previous_head": action["expected_head"],
            }, True
        if recovery["head"] == action["expected_head"]:
            return None, False
        raise ConflictError("Skill action outcome is uncertain; recovery is required")

    def _recover_shared(
        self, row: dict[str, Any], action: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, bool]:
        target = str(row["target_workspace_id"])
        desired = shared_materials_hash(self._shared.targets(target, action))
        base_generation = action["expected_snapshot_generation"]
        _files, current, metadata = shared_materials_snapshot(target)
        if (
            metadata.request_id == str(row["id"])
            and metadata.generation == base_generation + 1
            and current == desired
        ):
            return {
                "shared_snapshot_hash": desired,
                "shared_previous_snapshot_hash": action["expected_snapshot_hash"],
                "shared_snapshot_generation": metadata.generation,
            }, True
        if metadata.generation == base_generation and current == action["expected_snapshot_hash"]:
            return None, False
        raise ConflictError("Shared materials action outcome is uncertain; recovery is required")

    def recover(
        self, row: dict[str, Any], action: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, bool]:
        if not self._accepting(row):
            return None, False
        target = str(row["target_workspace_id"])
        kind = action["kind"]
        if kind == "workflow_draft_save":
            return self._recover_workflow(target, action)
        if kind == "node_prompt_save":
            return self._recover_prompt(target, action)
        if kind == "node_code_draft_save":
            return self._recover_code(row, action)
        if kind == "skill_version_save":
            require_skill_writable_in_workspace(self._job_db, action["skill_key"], target)
            return self._recover_skill(row, action)
        if kind == "shared_materials_save":
            return self._recover_shared(row, action)
        raise InvalidOperationError("Unsupported authoring action kind")

    def execute(self, row: dict[str, Any], action: dict[str, Any]) -> dict[str, Any]:
        try:
            return self._execute(row, action)
        except SkillEditValidationError as exc:
            raise AuthoringExecutionValidationError(str(exc), exc.errors) from exc
        except ConflictError as exc:
            # Every domain Conflict here is a pre-effect CAS/tag rejection.
            # Receipt and recovery conflicts live outside this wrapper.
            raise AuthoringExecutionConflictError(str(exc)) from exc

    def _execute(self, row: dict[str, Any], action: dict[str, Any]) -> dict[str, Any]:
        target = str(row["target_workspace_id"])
        kind = action["kind"]
        if kind == "workflow_draft_save":
            saved = save_workflow_draft_if_unchanged(
                self._job_db, target, action["definition_yaml"], action["expected_base_generation"]
            )
            return self._workflow_result(saved)
        if kind == "node_prompt_save":
            saved = save_node_prompt(
                self._job_db,
                target,
                action["node_key"],
                action["prompt"],
                action.get("prompt_mode"),
                expected_base_generation=action["expected_base_generation"],
            )
            return self._workflow_result(saved) | {"node_key": action["node_key"]}
        if kind == "node_code_draft_save":
            saved = self._node_codes.save_action_draft(
                target,
                action["node_key"],
                action["code"],
                self._created_by(row),
                action.get("change_note"),
                action.get("expected_draft_hash"),
                str(row["id"]),
            )
            return {
                "node_key": action["node_key"],
                "node_code_version": int(saved["version"]),
                "node_code_hash": str(saved["code_hash"]),
                "node_code_previous_hash": action.get("expected_draft_hash"),
            }
        if kind == "skill_version_save":
            files = [SkillFileWrite(item["path"], item["content"]) for item in action["files"]]
            saved = self._skills.save_action_version(
                action["skill_key"],
                files,
                action["new_tag"],
                action["message"],
                expected_head=action["expected_head"],
                request_id=str(row["id"]),
            )
            if saved is None:  # pragma: no cover - no propagation prepare callback is supplied
                raise NotFoundError("Skill action did not produce a version")
            return {
                "skill_key": action["skill_key"],
                "skill_tag": action["new_tag"],
                "skill_commit": str(saved["commit"]),
                "skill_previous_head": action["expected_head"],
            }
        if kind == "shared_materials_save":
            targets = self._shared.targets(target, action)
            shared_dir = self._shared.shared_dir(target)
            write_shared_materials(
                shared_dir,
                targets,
                shared_dir.parent.parent,
                expected_snapshot_hash=action["expected_snapshot_hash"],
                expected_snapshot_generation=action["expected_snapshot_generation"],
                action_request_id=str(row["id"]),
            )
            return {
                "shared_snapshot_hash": shared_materials_hash(targets),
                "shared_previous_snapshot_hash": action["expected_snapshot_hash"],
                "shared_snapshot_generation": action["expected_snapshot_generation"] + 1,
            }
        raise InvalidOperationError("Unsupported authoring action kind")
