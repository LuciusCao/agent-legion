from __future__ import annotations

import unicodedata
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)


def _reject_controls(value: str) -> str:
    if any(unicodedata.category(character) == "Cc" for character in value):
        raise ValueError("label must not contain control characters")
    return value


JobLabelColor = Literal["blue", "orange", "green", "purple", "red", "teal", "pink", "brown"]
JobLabelName = Annotated[
    str,
    StringConstraints(min_length=1, max_length=80, strip_whitespace=True),
    AfterValidator(_reject_controls),
]


class JobLabelCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: JobLabelName
    color: JobLabelColor | None = None


class JobLabelPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: JobLabelName | None = None
    color: JobLabelColor | None = None

    @model_validator(mode="after")
    def require_change(self):
        if self.name is None and self.color is None:
            raise ValueError("name or color is required")
        return self


class JobLabelRecordResponse(BaseModel):
    id: str
    workspace_id: str
    name: str
    color: JobLabelColor
    job_count: int = Field(ge=0)
    created_at: str
    updated_at: str


class JobLabelCatalogResponse(BaseModel):
    labels: list[JobLabelRecordResponse]
    palette: list[JobLabelColor]


class JobLabelDeleteResponse(BaseModel):
    id: str
    removed_job_count: int = Field(ge=0)


class JobLabelAssociationDeleteResponse(BaseModel):
    job_id: str
    label_id: str
    removed: bool
    label: JobLabelRecordResponse
