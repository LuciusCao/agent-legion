"""Strict pending-action payloads for explicit-target Studio authoring (#1636)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from server.app.skill_authoring_limits import SKILL_CONTENT_MAX_CHARS

_SHA256 = r"^[0-9a-f]{64}$"
_GIT_HEAD = r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StudioAgentAuthoringFile(_StrictModel):
    path: str = Field(min_length=1, max_length=512)
    content: str = Field(max_length=SKILL_CONTENT_MAX_CHARS)


class StudioAgentWorkflowDraftSaveAction(_StrictModel):
    kind: Literal["workflow_draft_save"]
    definition_yaml: str = Field(min_length=1)
    expected_base_generation: int = Field(ge=0)

    @field_validator("definition_yaml")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("definition_yaml must not be blank")
        return value


class StudioAgentNodeCodeDraftSaveAction(_StrictModel):
    kind: Literal["node_code_draft_save"]
    node_key: str = Field(min_length=1)
    code: str
    change_note: str | None = None
    expected_draft_hash: str | None = Field(default=None, pattern=_SHA256)


class StudioAgentNodePromptSaveAction(_StrictModel):
    kind: Literal["node_prompt_save"]
    node_key: str = Field(min_length=1)
    prompt: str
    prompt_mode: Literal["append", "overwrite"] | None = None
    expected_base_generation: int = Field(ge=0)


class StudioAgentSkillVersionSaveAction(_StrictModel):
    kind: Literal["skill_version_save"]
    skill_key: str = Field(min_length=1)
    files: list[StudioAgentAuthoringFile] = Field(min_length=1, max_length=100)
    new_tag: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=4096)
    expected_head: str = Field(pattern=_GIT_HEAD)


class StudioAgentSharedMaterialsSaveAction(_StrictModel):
    kind: Literal["shared_materials_save"]
    files: list[StudioAgentAuthoringFile] = Field(min_length=1, max_length=100)
    expected_snapshot_hash: str = Field(pattern=_SHA256)
    expected_snapshot_generation: int = Field(ge=0)


StudioAgentAuthoringAction = Annotated[
    StudioAgentWorkflowDraftSaveAction
    | StudioAgentNodeCodeDraftSaveAction
    | StudioAgentNodePromptSaveAction
    | StudioAgentSkillVersionSaveAction
    | StudioAgentSharedMaterialsSaveAction,
    Field(discriminator="kind"),
]


class StudioAgentAuthoringActionResult(_StrictModel):
    workflow_generation: int | None = Field(default=None, ge=0)
    workflow_definition_hash: str | None = Field(default=None, pattern=_SHA256)
    node_key: str | None = None
    node_code_version: int | None = Field(default=None, ge=1)
    node_code_hash: str | None = Field(default=None, pattern=_SHA256)
    node_code_previous_hash: str | None = Field(default=None, pattern=_SHA256)
    skill_key: str | None = None
    skill_tag: str | None = None
    skill_commit: str | None = Field(default=None, pattern=_GIT_HEAD)
    skill_previous_head: str | None = Field(default=None, pattern=_GIT_HEAD)
    shared_snapshot_hash: str | None = Field(default=None, pattern=_SHA256)
    shared_previous_snapshot_hash: str | None = Field(default=None, pattern=_SHA256)
    shared_snapshot_generation: int | None = Field(default=None, ge=0)
