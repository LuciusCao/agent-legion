from __future__ import annotations

import json
from typing import Any

from server.app.jobs.queries.batch_queue import RunQueueQueriesMixin
from server.app.jobs.queries.batch_queue_sql import RUN_UPSERT_CONFLICT
from server.app.jobs.queries.run_healing import deterministic_run_id
from server.app.jobs.queries.shared_resources.job_pins import SharedResourceJobPinQueriesMixin
from server.app.jobs.queries.studio_agent_run_acceptances import (
    record_studio_agent_run_acceptance_tx,
)

# Shared with the plan-shape pin test (tests/db/test_run_job_status_counts_migration.py):
# a copy of the SQL there would silently drift if this one changes (#358 review).
RUN_STATUS_COUNTS_SQL = (
    "select status, sum(cnt) as cnt from ("
    " select status, cnt from run_job_status_counts where run_id=%s"
    " union all"
    " select status, delta as cnt from run_job_status_count_deltas where run_id=%s"
    ") counts group by status having sum(cnt)<>0"
)


class RunQueriesMixin(SharedResourceJobPinQueriesMixin, RunQueueQueriesMixin):
    def create_run(
        self,
        workflow_key: str,
        source_kind: str,
        digest_payload: dict[str, Any],
        workspace_id: str,
        status: str = "created",
        frozen_pins: dict[str, Any] | None = None,
        queue_payload: dict[str, Any] | None = None,
        created_by: str = "",
    ) -> dict[str, Any]:
        """Insert (or upsert) a run; ``digest_payload`` only derives the id.

        The deterministic id keeps re-submitting identical intake input a
        no-op (the upsert clause requeues only failed runs). Frozen pins
        (node_code_versions / agent_versions / quality_replay) persist on the
        run row; per-job frozen configs/inputs land on the jobs rows created
        by the caller (RUN-FREEZE-001). On an id conflict the pins refresh
        only while the existing run owns no jobs (jobs deleted after a
        republish, or the async intake carrier before its first chunk); a run
        with live jobs keeps the pins those jobs were created with.
        ``queue_payload`` is the async intake working state, empty for sync runs.
        """
        run_id = deterministic_run_id(workspace_id, workflow_key, source_kind, digest_payload)
        queue_json = (
            json.dumps(queue_payload, ensure_ascii=False, sort_keys=True)
            if queue_payload is not None
            else ""
        )
        with self.connect() as conn:
            from server.app.jobs.queries.shared_resources.run_accept import (
                inherit_replay_resource_freeze,
            )

            inherited = inherit_replay_resource_freeze(conn, workspace_id, frozen_pins or {})
            pins_json = json.dumps(inherited, ensure_ascii=False, sort_keys=True)
            conn.execute(
                f"""
                insert into runs(
                  id, workspace_id, source_kind, status,
                  frozen_pins_json, queue_payload_json, created_by
                ) values (%s, %s, %s, %s, %s, %s, %s)
                {RUN_UPSERT_CONFLICT}
                """,
                (run_id, workspace_id, source_kind, status, pins_json, queue_json, created_by),
            )
            record_studio_agent_run_acceptance_tx(conn, created_by, run_id)
            row = conn.execute("select * from runs where id=%s", (run_id,)).fetchone()
        if row is None:
            raise RuntimeError("run upsert did not return a row")
        return dict(row)

    def delete_run_without_jobs(self, run_id: str) -> None:
        """Delete a run only while it owns no jobs (creation compensation)."""
        # create_run commits before create_jobs_bulk runs; when job creation
        # fails the run row would otherwise be orphaned. The not-exists guard
        # keeps a deterministic-id resubmission that already owns jobs.
        with self.connect() as conn:
            conn.execute(
                "delete from runs where id=%s and not exists (select 1 from jobs where run_id=%s)",
                (run_id, run_id),
            )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        if not run_id:
            return None
        with self._connect_read() as conn:
            row = conn.execute("select * from runs where id=%s", (run_id,)).fetchone()
        return dict(row) if row else None

    def list_runs(
        self, workspace_id: str, limit: int = 100, *, include_internal: bool = False
    ) -> list[dict[str, Any]]:
        visible = "" if include_internal else " and source_kind<>'run_expansion_planning'"
        with self._connect_read() as conn:
            rows = conn.execute(
                f"select * from runs where workspace_id=%s{visible}"
                " order by created_at desc, id desc limit %s",
                (workspace_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def count_jobs_by_status_in_run(self, run_id: str) -> dict[str, int]:
        # Read the indexed base plus its normally tiny pending delta tail,
        # never the run's whole jobs slice. The run detail endpoint polls
        # this per refresh (up to 10^6 jobs per run).
        with self._connect_read() as conn:
            rows = conn.execute(RUN_STATUS_COUNTS_SQL, (run_id, run_id)).fetchall()
        return {str(row["status"]): int(row["cnt"]) for row in rows}
