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
    model_validator,
)

from server.app.routes.job_label_catalog_contracts import JobLabelColor, JobLabelName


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
    label: JobLabelName | None = None
    label_id: str | None = Field(default=None, min_length=1, max_length=128)
    color: JobLabelColor | None = None

    @field_validator("job_ids")
    @classmethod
    def reject_control_characters_in_job_ids(cls, value: list[str]) -> list[str]:
        if any(_has_control_characters(job_id) for job_id in value):
            raise ValueError("job_ids must not contain control characters")
        return value

    @field_validator("label_id")
    @classmethod
    def reject_control_characters_in_label_id(cls, value: str | None) -> str | None:
        if value is not None and _has_control_characters(value):
            raise ValueError("label_id must not contain control characters")
        return value

    @model_validator(mode="after")
    def require_exactly_one_label_identity(self):
        if (self.label is None) == (self.label_id is None):
            raise ValueError("exactly one of label and label_id is required")
        if self.label_id is not None and self.color is not None:
            raise ValueError("color is only accepted with label")
        return self


class BatchAddJobLabelResponse(BaseModel):
    label: str
    label_id: str
    selected_count: int = Field(ge=0)
    added_count: int = Field(ge=0)
    existing_count: int = Field(ge=0)
