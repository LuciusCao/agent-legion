"""User-facing job visibility with an explicit scheduler-only internal read."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from server.app.jobs.queries.job_bulk_sql import id_chunks

USER_VISIBLE_JOB_CLAUSE = """
not exists (
  select 1 from runs internal_run
  where internal_run.id = jobs.run_id
    and internal_run.source_kind = 'run_expansion_planning'
)
"""


def user_job_workspace(job_db: Any, job_id: str) -> str | None:
    with job_db._connect_read() as conn:
        row = conn.execute(
            f"select jobs.workspace_id from jobs where jobs.id=%s and {USER_VISIBLE_JOB_CLAUSE}",
            (job_id,),
        ).fetchone()
    return str(row["workspace_id"]) if row else None


def list_user_jobs_by_ids(
    job_db: Any,
    workspace_id: str,
    job_ids: Sequence[str],
    *,
    include_internal: bool = False,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    visible = "" if include_internal else f" and {USER_VISIBLE_JOB_CLAUSE}"
    for chunk in id_chunks(job_ids):
        placeholders = ",".join("%s" for _ in chunk)
        sql = (
            "select * from jobs where jobs.workspace_id=%s"
            f" and jobs.id in ({placeholders}){visible}"
        )
        with job_db._connect_read() as conn:
            rows.extend(dict(row) for row in conn.execute(sql, [workspace_id, *chunk]))
    return rows


def list_internal_planning_job_ids(job_db: Any, job_ids: Sequence[str]) -> list[str]:
    internal: list[str] = []
    for chunk in id_chunks(job_ids):
        placeholders = ",".join("%s" for _ in chunk)
        with job_db._connect_read() as conn:
            rows = conn.execute(
                "select jobs.id from jobs join runs on runs.id=jobs.run_id"
                f" where jobs.id in ({placeholders})"
                " and runs.source_kind='run_expansion_planning'",
                chunk,
            )
            internal.extend(str(row["id"]) for row in rows)
    return internal


def internal_planning_job_status_rows(job_db: Any, workspace_id: str) -> list[Any]:
    with job_db._connect_read() as conn:
        rows = conn.execute(
            "select jobs.status, count(*) as cnt from jobs join runs on runs.id=jobs.run_id"
            " where jobs.workspace_id=%s and runs.source_kind='run_expansion_planning'"
            " group by jobs.status",
            (workspace_id,),
        ).fetchall()
    return list(rows)


def visible_explicit_job_ids(job_db: Any, job_ids: Sequence[str]) -> list[str]:
    ids = list(job_ids)
    internal = set(list_internal_planning_job_ids(job_db, ids))
    return [job_id for job_id in ids if job_id not in internal]


def user_visible_workspace_where(clauses: Sequence[str]) -> str:
    extra = "".join(f" and {clause}" for clause in clauses)
    return f" where workspace_id = %s and {USER_VISIBLE_JOB_CLAUSE}{extra}"
