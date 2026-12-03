"""Claim-identity CAS for run expansion planning assignment and outcomes."""

from __future__ import annotations

import json
from typing import Any


class RunExpansionAttemptQueries:
    def __init__(self, job_db: Any) -> None:
        self._job_db = job_db

    @staticmethod
    def _identity(batch: dict[str, Any]) -> tuple[str, str, str]:
        payload = json.loads(str(batch["target_spec_json"]))
        return (
            str(batch["run_id"]),
            str(batch.get("planning_job_id") or ""),
            str(int(payload.get("planning_attempt") or 1)),
        )

    def assign_job(self, batch: dict[str, Any], planning_job_id: str) -> dict[str, Any] | None:
        run_id, _claimed_job_id, attempt = self._identity(batch)
        with self._job_db.write() as conn:
            row = conn.execute(
                """
                update run_batches set planning_job_id=%s, updated_at=current_timestamp
                where run_id=%s and status in ('planning', 'running')
                  and target_spec_json::jsonb->>'phase'='planning'
                  and (planning_job_id='' or planning_job_id=%s)
                  and coalesce(target_spec_json::jsonb->>'planning_attempt', '1')=%s
                returning *
                """,
                (planning_job_id, run_id, planning_job_id, attempt),
            ).fetchone()
        return dict(row) if row else None

    def release(
        self,
        batch: dict[str, Any],
        *,
        error_message: str = "",
        backoff_seconds: float = 1.0,
    ) -> dict[str, Any] | None:
        run_id, planning_job_id, attempt = self._identity(batch)
        with self._job_db.write() as conn:
            row = conn.execute(
                """
                update run_batches
                set status='planning', error_message=%s, updated_at=current_timestamp,
                    planning_not_before=current_timestamp + (%s * interval '1 second')
                where run_id=%s and status='running'
                  and target_spec_json::jsonb->>'phase'='planning'
                  and planning_job_id=%s
                  and coalesce(target_spec_json::jsonb->>'planning_attempt', '1')=%s
                returning *
                """,
                (error_message[:1000], backoff_seconds, run_id, planning_job_id, attempt),
            ).fetchone()
        return dict(row) if row else None

    def complete(
        self, batch: dict[str, Any], *, target_spec: dict[str, Any], items_total: int
    ) -> dict[str, Any] | None:
        run_id, planning_job_id, attempt = self._identity(batch)
        spec_json = json.dumps(target_spec, ensure_ascii=False, sort_keys=True)
        with self._job_db.write() as conn:
            row = conn.execute(
                """
                update run_batches
                set status='awaiting_confirmation', target_spec_json=%s, items_total=%s,
                    next_index=0, jobs_created=0, chunk_errors_json='[]', error_message='',
                    planning_not_before=null, resume_status='', finished_at=null,
                    updated_at=current_timestamp
                where run_id=%s and status='running'
                  and target_spec_json::jsonb->>'phase'='planning'
                  and planning_job_id=%s
                  and coalesce(target_spec_json::jsonb->>'planning_attempt', '1')=%s
                returning *
                """,
                (spec_json, items_total, run_id, planning_job_id, attempt),
            ).fetchone()
            if row is not None:
                conn.execute(
                    """
                    update runs
                    set created_count=(select count(*) from jobs where run_id=%s),
                        status='created', error_message='', updated_at=current_timestamp
                    where id=%s
                    """,
                    (run_id, run_id),
                )
        return dict(row) if row else None

    def fail(self, batch: dict[str, Any], *, error_message: str) -> dict[str, Any] | None:
        """Fail only the claimed attempt; the run sync shares the CAS transaction."""
        run_id, planning_job_id, attempt = self._identity(batch)
        with self._job_db.write() as conn:
            row = conn.execute(
                """
                update run_batches
                set status='failed', error_message=%s, updated_at=current_timestamp,
                    finished_at=current_timestamp
                where run_id=%s and status='running'
                  and target_spec_json::jsonb->>'phase'='planning'
                  and planning_job_id=%s
                  and coalesce(target_spec_json::jsonb->>'planning_attempt', '1')=%s
                returning *
                """,
                (error_message[:1000], run_id, planning_job_id, attempt),
            ).fetchone()
            if row is not None:
                conn.execute(
                    """
                    update runs set status='failed', error_message=%s, updated_at=current_timestamp
                    where id=%s
                    """,
                    (error_message[:1000], run_id),
                )
        return dict(row) if row else None
