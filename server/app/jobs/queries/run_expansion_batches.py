"""CAS queries for internal run expansion planning and confirmation (#1565)."""

from __future__ import annotations

import json
from typing import Any

from server.app.jobs.queries import studio_agent_run_acceptances
from server.app.jobs.queries.run_healing import deterministic_run_id
from server.app.jobs.queries.shared_resources.run_accept import resolve_current_resource_pins_tx
from server.app.workflows.shared_resources import resource_freeze_from_run, resource_pins_hash


class RunExpansionBatchQueries:
    """CAS adjunct for expansion-only run_batches states and recovery."""

    def __init__(self, job_db: Any) -> None:
        self._job_db = job_db

    def accepted_run_id(
        self,
        workspace_id: str,
        workflow_key: str,
        source_kind: str,
        digest_payload: dict[str, Any],
        declarations: Any,
    ) -> str:
        digest = dict(digest_payload)
        if declarations:
            with self._job_db.write() as conn:
                freeze = resolve_current_resource_pins_tx(conn, workspace_id, declarations)
            digest["shared_resource_pins"] = freeze["pins_hash"]
        return deterministic_run_id(workspace_id, workflow_key, source_kind, digest)

    def accept_planning_run(
        self,
        parent_run: dict[str, Any],
        *,
        workspace_id: str,
        workflow_key: str,
    ) -> dict[str, Any]:
        """Accept an internal planning run with the parent's exact complete freeze."""
        pins_hash = resource_pins_hash(resource_freeze_from_run(parent_run))
        digest_payload = {"parent_run_id": str(parent_run["id"])}
        if pins_hash:
            digest_payload["shared_resource_pins"] = pins_hash
        result: dict[str, Any] = self._job_db.create_run(
            workflow_key,
            "run_expansion_planning",
            digest_payload,
            workspace_id=workspace_id,
            status="created",
            frozen_pins=json.loads(str(parent_run["frozen_pins_json"] or "{}")),
        )
        return result

    def transition_run_batch(
        self, run_id: str, *, from_statuses: tuple[str, ...], to_status: str
    ) -> dict[str, Any] | None:
        terminal = to_status in ("completed", "cancelled", "failed")
        with self._job_db.write() as conn:
            row = conn.execute(
                """
                update run_batches
                set status=%s, updated_at=current_timestamp,
                    resume_status=case when %s='paused' then (
                      case
                        when status='awaiting_confirmation' then 'awaiting_confirmation'
                        when status='planning' or (
                          status='running' and target_spec_json::jsonb->>'phase'='planning'
                        ) then 'planning'
                        else 'pending'
                      end
                    ) else resume_status end,
                    finished_at=case when %s then current_timestamp else finished_at end
                where run_id=%s and status=ANY(%s)
                returning *
                """,
                (to_status, to_status, terminal, run_id, list(from_statuses)),
            ).fetchone()
        return dict(row) if row else None

    def resume(self, run_id: str) -> dict[str, Any] | None:
        with self._job_db.write() as conn:
            row = conn.execute(
                """
                update run_batches
                set status=case
                      when status='awaiting_confirmation' then 'pending'
                      when resume_status='planning' then 'planning'
                      when resume_status='awaiting_confirmation' then 'awaiting_confirmation'
                      else 'pending'
                    end,
                    target_spec_json=case when status='awaiting_confirmation' then
                      jsonb_set(target_spec_json::jsonb, '{phase}', '\"feeding\"'::jsonb, true)::text
                      else target_spec_json end,
                    resume_status='', planning_not_before=null, updated_at=current_timestamp
                where run_id=%s and status in ('paused', 'awaiting_confirmation')
                returning *
                """,
                (run_id,),
            ).fetchone()
        return dict(row) if row else None

    def reset(
        self,
        run_id: str,
        *,
        target_spec: dict[str, Any],
        items_total: int,
        restart_planning: bool,
        created_by: str = "",  # fmt: skip
    ) -> dict[str, Any] | None:
        spec_json = json.dumps(target_spec, ensure_ascii=False, sort_keys=True)
        with self._job_db.write() as conn:
            row = conn.execute(
                """
                update run_batches
                set status=case
                      when %s then 'planning'
                      when %s::jsonb->>'phase'='awaiting_confirmation' then 'awaiting_confirmation'
                      else 'pending'
                    end,
                    target_spec_json=%s, next_index=0, items_total=%s, jobs_created=0,
                    chunk_errors_json='[]', error_message='', finished_at=null, archived_at=null,
                    planning_job_id=case when %s then '' else planning_job_id end,
                    planning_not_before=null, resume_status='', updated_at=current_timestamp
                where run_id=%s and (
                  status in ('failed', 'cancelled')
                  or (status='completed'
                      and (select count(*) from jobs where run_id=%s) < jobs_created)
                )
                returning *
                """,
                (
                    restart_planning,
                    spec_json,
                    spec_json,
                    items_total,
                    restart_planning,
                    run_id,
                    run_id,
                ),
            ).fetchone()
            studio_agent_run_acceptances.record_studio_agent_run_acceptance_tx(conn, created_by, run_id) if row is not None else None  # fmt: skip
        return dict(row) if row else None

    def set_planning_job(self, run_id: str, planning_job_id: str) -> dict[str, Any] | None:
        with self._job_db.write() as conn:
            row = conn.execute(
                """
                update run_batches set planning_job_id=%s, updated_at=current_timestamp
                where run_id=%s and status in ('planning', 'running')
                  and target_spec_json::jsonb->>'phase'='planning'
                  and (planning_job_id='' or planning_job_id=%s)
                returning *
                """,
                (planning_job_id, run_id, planning_job_id),
            ).fetchone()
        return dict(row) if row else None

    def release_planning(
        self, run_id: str, *, error_message: str = "", backoff_seconds: float = 1.0
    ) -> dict[str, Any] | None:
        with self._job_db.write() as conn:
            row = conn.execute(
                """
                update run_batches
                set status='planning', error_message=%s, updated_at=current_timestamp,
                    planning_not_before=current_timestamp + (%s * interval '1 second')
                where run_id=%s and status='running'
                  and target_spec_json::jsonb->>'phase'='planning'
                returning *
                """,
                (error_message[:1000], backoff_seconds, run_id),
            ).fetchone()
        return dict(row) if row else None

    def complete_planning(
        self, run_id: str, *, target_spec: dict[str, Any], items_total: int
    ) -> dict[str, Any] | None:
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
                returning *
                """,
                (spec_json, items_total, run_id),
            ).fetchone()
        return dict(row) if row else None
