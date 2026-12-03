"""Consistent source-row freezing for immutable release package intake (#120)."""

from __future__ import annotations

from typing import Any

from server.app.jobs.queries.job_bulk_sql import id_chunks, lock_job_mutations_sorted
from server.app.services.job_errors import ConflictError


class ReleasePackageSourceChangedError(ConflictError):
    def __init__(self) -> None:
        message = "Selected jobs or artifacts changed during package acceptance; retry the request"
        self.payload = {"message": message}
        super().__init__(message)


def list_release_artifact_rows_tx(
    conn: Any, workspace_id: str, job_ids: list[str]
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for chunk in id_chunks(job_ids):
        placeholders = ",".join("%s" for _ in chunk)
        batch = conn.execute(
            f"""
            select a.* from job_artifacts a
            join jobs j on j.id=a.job_id
            where j.workspace_id=%s and a.job_id in ({placeholders})
            order by a.job_id, a.name, a.node_key
            """,
            [workspace_id, *chunk],
        ).fetchall()
        rows.extend(dict(row) for row in batch)
    return rows


def revalidate_release_package_sources(
    conn: Any,
    workspace_id: str,
    job_ids: list[str],
    *,
    expected_jobs: list[dict[str, Any]],
    expected_artifact_rows: list[dict[str, Any]],
) -> None:
    lock_job_mutations_sorted(conn, job_ids)
    current_jobs: dict[str, dict[str, Any]] = {}
    for chunk in id_chunks(job_ids):
        placeholders = ",".join("%s" for _ in chunk)
        rows = conn.execute(
            f"select * from jobs where workspace_id=%s and id in ({placeholders})",
            [workspace_id, *chunk],
        ).fetchall()
        current_jobs.update({str(row["id"]): dict(row) for row in rows})
    frozen_jobs = {str(row["id"]): row for row in expected_jobs}
    current_artifact_rows = list_release_artifact_rows_tx(conn, workspace_id, job_ids)
    if frozen_jobs != current_jobs or expected_artifact_rows != current_artifact_rows:
        raise ReleasePackageSourceChangedError
