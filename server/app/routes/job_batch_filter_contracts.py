"""Shared filter payload for workspace job batch selections."""

from __future__ import annotations

from typing import Self

from pydantic import BaseModel, Field, field_validator, model_validator

from server.app.jobs.queries.job_filtering import JobListFilter
from server.app.routes.job_label_contracts import validate_job_label_filter


class JobFilterPayload(BaseModel):
    """Job list filter embedded in batch requests; mirrors the list query params."""

    status: str | None = None
    search: str | None = None
    workflow_version: int | None = None
    workflow_version_none: bool = False
    active_node_key: str | None = None
    packed: int | None = None
    paused: bool | None = None
    label: str | None = Field(default=None, min_length=1, max_length=80)

    @field_validator("label")
    @classmethod
    def check_label(cls, value: str | None) -> str | None:
        return validate_job_label_filter(value)

    def to_filter(self) -> JobListFilter:
        return JobListFilter(
            status=self.status,
            search=self.search,
            workflow_version=self.workflow_version,
            workflow_version_none=self.workflow_version_none,
            active_node_key=self.active_node_key,
            packed=self.packed,
            paused=self.paused,
            label=self.label,
        )


class JobSelectionMixin(BaseModel):
    """Batch target selection: exactly one of explicit ``job_ids`` or ``filter``."""

    job_ids: list[str] | None = None
    filter: JobFilterPayload | None = None
    exclude_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_job_selection(self) -> Self:
        if (self.job_ids is None) == (self.filter is None):
            raise ValueError("Provide exactly one of job_ids or filter")
        return self

    def resolved_filter(self) -> JobListFilter | None:
        return self.filter.to_filter() if self.filter is not None else None
