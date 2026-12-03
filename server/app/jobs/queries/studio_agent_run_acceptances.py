"""Request-scoped accepted run identities, including idempotent existing batches."""

from __future__ import annotations

from typing import Any

from server.app.jobs.queries.connection import ConnectionQueriesMixin

_MARKER = "studio-agent-action:"


def _request_id(created_by: str) -> str:
    if not created_by.startswith("user:") or _MARKER not in created_by:
        return ""
    request_id = created_by.rsplit(_MARKER, 1)[1]
    if len(request_id) != 32 or any(char not in "0123456789abcdef" for char in request_id):
        return ""
    return request_id


def record_studio_agent_run_acceptance_tx(conn: Any, created_by: str, run_id: str) -> None:
    request_id = _request_id(created_by)
    if not request_id:
        return
    conn.execute(
        "insert into studio_agent_action_run_acceptances(request_id, run_id)"
        " values (%s, %s) on conflict(request_id, run_id) do nothing",
        (request_id, run_id),
    )


def resume_studio_agent_run_batch(
    job_db: Any, target_workspace_id: str, run_id: str
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    run = job_db.get_run(run_id)
    if run is None or str(run["workspace_id"]) != target_workspace_id:
        return None
    with job_db.write() as conn:
        row = conn.execute(
            "update run_batches set status='pending',"
            " target_spec_json=jsonb_set(target_spec_json::jsonb, '{phase}',"
            " '\"feeding\"'::jsonb, true)::text,"
            " resume_status='', planning_not_before=null, updated_at=current_timestamp"
            " where run_id=%s and status='awaiting_confirmation' returning *",
            (run_id,),
        ).fetchone()
    return (run, dict(row)) if row else None


class StudioAgentRunAcceptanceQueriesMixin(ConnectionQueriesMixin):
    def record_studio_agent_run_acceptance(self, created_by: str, run_id: str) -> None:
        with self.write() as conn:
            record_studio_agent_run_acceptance_tx(conn, created_by, run_id)

    def get_studio_agent_run_batches_by_created_by(
        self, target_workspace_id: str, created_by: str
    ) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute(
                "select b.* from run_batches b where b.workspace_id=%s"
                " and (b.created_by=%s or exists ("
                " select 1 from studio_agent_action_run_acceptances a"
                " where a.request_id=%s and a.run_id=b.run_id"
                " )) order by b.created_at desc, b.run_id desc limit 2",
                (target_workspace_id, created_by, _request_id(created_by)),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_studio_agent_runs_by_created_by(
        self, target_workspace_id: str, created_by: str
    ) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute(
                "select r.* from runs r where r.workspace_id=%s"
                " and (r.created_by=%s or exists ("
                " select 1 from studio_agent_action_run_acceptances a"
                " where a.request_id=%s and a.run_id=r.id"
                " )) order by r.created_at, r.id",
                (target_workspace_id, created_by, _request_id(created_by)),
            ).fetchall()
        return [dict(row) for row in rows]
