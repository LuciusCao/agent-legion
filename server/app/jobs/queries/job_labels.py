from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from server.app.jobs.queries.job_bulk import JobBulkQueriesMixin
from server.app.jobs.queries.job_visibility import USER_VISIBLE_JOB_CLAUSE
from server.app.services.job_errors import NotFoundError


@dataclass(frozen=True)
class JobLabelMutationResult:
    label: str
    selected_count: int
    inserted_job_ids: tuple[str, ...]

    @property
    def added_count(self) -> int:
        return len(self.inserted_job_ids)

    @property
    def existing_count(self) -> int:
        return self.selected_count - self.added_count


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


def job_label_counts(conn: Any, where: str, params: list[Any]) -> dict[str, int]:
    rows = conn.execute(
        "select job_labels.label, count(*) as cnt from job_labels"
        f" join jobs on jobs.id=job_labels.job_id{where} group by job_labels.label",
        params,
    )
    return {str(row["label"]): int(row["cnt"]) for row in rows}


class JobLabelQueriesMixin(JobBulkQueriesMixin):
    def add_job_labels(
        self,
        workspace_id: str,
        job_ids: Sequence[str],
        label: str,
    ) -> JobLabelMutationResult:
        selected = sorted(set(job_ids))
        label = label.strip()
        if not selected:
            return JobLabelMutationResult(label, 0, ())
        with self.write() as conn:
            matched = conn.execute(
                f"""
                select jobs.id from jobs
                where jobs.id = any(%s::text[])
                  and jobs.workspace_id = %s
                  and {USER_VISIBLE_JOB_CLAUSE}
                order by jobs.id
                for key share
                """,
                (selected, workspace_id),
            ).fetchall()
            if len(matched) != len(selected):
                raise NotFoundError("Job not found")
            inserted = conn.execute(
                """
                insert into job_labels(job_id, label)
                select requested.job_id, %s
                from unnest(%s::text[]) as requested(job_id)
                order by requested.job_id
                on conflict (job_id, label) do nothing
                returning job_id
                """,
                (label, selected),
            ).fetchall()
        inserted_ids = tuple(sorted(str(row["job_id"]) for row in inserted))
        return JobLabelMutationResult(label, len(selected), inserted_ids)

    def list_job_labels(
        self,
        workspace_id: str,
        job_ids: Sequence[str],
    ) -> dict[str, list[str]]:
        selected = list(dict.fromkeys(job_ids))
        grouped: dict[str, list[str]] = {job_id: [] for job_id in selected}
        if not selected:
            return grouped
        with self._connect_read() as conn:
            rows = conn.execute(
                f"""
                select job_labels.job_id, job_labels.label from job_labels
                join jobs on jobs.id = job_labels.job_id
                where jobs.workspace_id = %s
                  and job_labels.job_id = any(%s::text[])
                  and {USER_VISIBLE_JOB_CLAUSE}
                """,
                (workspace_id, selected),
            ).fetchall()
        for row in rows:
            grouped[str(row["job_id"])].append(str(row["label"]))
        return {job_id: sorted(labels) for job_id, labels in grouped.items()}
