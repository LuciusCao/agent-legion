from __future__ import annotations

import unicodedata
from typing import Annotated

from fastapi import Query
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)


def _has_control_characters(value: str) -> bool:
    return any(unicodedata.category(character) == "Cc" for character in value)


def validate_job_label_filter(value: str | None) -> str | None:
    if value is not None and _has_control_characters(value):
        raise ValueError("label must not contain control characters")
    return value


JobLabelQuery = Annotated[
    str | None,
    Query(min_length=1, max_length=80),
    AfterValidator(validate_job_label_filter),
]


class BatchAddJobLabelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_ids: list[Annotated[str, StringConstraints(min_length=1)]] = Field(
        min_length=1,
        max_length=500,
    )
    label: str = Field(min_length=1, max_length=80)

    @field_validator("job_ids")
    @classmethod
    def reject_control_characters_in_job_ids(cls, value: list[str]) -> list[str]:
        if any(_has_control_characters(job_id) for job_id in value):
            raise ValueError("job_ids must not contain control characters")
        return value

    @field_validator("label", mode="before")
    @classmethod
    def trim_label(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("label")
    @classmethod
    def reject_control_characters_in_label(cls, value: str) -> str:
        if _has_control_characters(value):
            raise ValueError("label must not contain control characters")
        return value


class BatchAddJobLabelResponse(BaseModel):
    label: str
    selected_count: int = Field(ge=0)
    added_count: int = Field(ge=0)
    existing_count: int = Field(ge=0)
