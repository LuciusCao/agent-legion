from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from server.app.db.migrations.job_label_catalog import JOB_LABEL_PALETTE
from server.app.jobs.queries.job_bulk import JobBulkQueriesMixin


@dataclass(frozen=True)
class JobLabelMutationResult:
    label: str
    selected_count: int
    inserted_job_ids: tuple[str, ...]
    label_id: str = ""
    affected_job_ids: tuple[str, ...] = ()
    catalog_changed: bool = False
    color: str = ""

    @property
    def added_count(self) -> int:
        return len(self.inserted_job_ids)

    @property
    def existing_count(self) -> int:
        return self.selected_count - self.added_count

    @property
    def changed_job_ids(self) -> tuple[str, ...]:
        return self.affected_job_ids or self.inserted_job_ids


def legacy_job_label_color(label: str) -> str:
    digest = hashlib.sha256(label.encode("utf-8")).digest()
    return JOB_LABEL_PALETTE[digest[0] % len(JOB_LABEL_PALETTE)]


def add_label_filter(
    label: str | None,
    clauses: list[str],
    params: list[Any],
) -> tuple[list[str], list[Any]]:
    if label is not None:
        clauses.append(
            "exists (select 1 from job_labels"
            " where job_labels.job_id = jobs.id and job_labels.label = %s)"
        )
        params.append(label)
    return clauses, params


def job_label_facets(
    conn: Any, where: str, params: list[Any]
) -> tuple[dict[str, int], dict[str, str]]:
    where = where.replace("where workspace_id =", "where jobs.workspace_id =", 1)
    rows = conn.execute(
        "select job_labels.label, job_label_catalog.color, count(*) as cnt from job_labels"
        " join jobs on jobs.id=job_labels.job_id"
        " left join job_label_catalog on job_label_catalog.id=job_labels.label_id"
        " and job_label_catalog.workspace_id=jobs.workspace_id"
        f"{where} group by job_labels.label, job_label_catalog.color",
        params,
    )
    counts: dict[str, int] = {}
    colors: dict[str, str] = {}
    for row in rows:
        label = str(row["label"])
        counts[label] = counts.get(label, 0) + int(row["cnt"])
        if row["color"] is not None:
            colors[label] = str(row["color"])
        else:
            colors.setdefault(label, legacy_job_label_color(label))
    return counts, colors


class JobLabelQueriesMixin(JobBulkQueriesMixin):
    def add_job_labels(
        self,
        workspace_id: str,
        job_ids: Sequence[str],
        label: str,
        *,
        color: str | None = None,
        actor: Mapping[str, Any],
    ) -> JobLabelMutationResult:
        return self.add_job_labels_authorized(  # type: ignore[attr-defined,no-any-return]
            workspace_id,
            job_ids,
            label=label,
            color=color,
            actor=actor,
        )

    def list_job_labels(
        self,
        workspace_id: str,
        job_ids: Sequence[str],
    ) -> dict[str, list[str]]:
        return self.list_job_label_projection(workspace_id, job_ids)[0]  # type: ignore[attr-defined,no-any-return]
