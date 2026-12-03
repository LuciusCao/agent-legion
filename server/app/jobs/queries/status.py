from __future__ import annotations

import server.app.jobs.queries.job_visibility as job_visibility
from server.app.jobs.queries.connection import ConnectionQueriesMixin


def _fold_job_status_counts(rows) -> dict[str, int]:
    result: dict[str, int] = {}
    for row in rows:
        status = "pending" if row["status"] == "queued" else row["status"]
        result[status] = result.get(status, 0) + int(row["cnt"])
    return result


class JobStatusQueriesMixin(ConnectionQueriesMixin):
    def count_jobs_by_status(self, workspace_id: str) -> dict[str, int]:
        # Read the compact base plus its normally tiny pending delta tail and
        # subtract internal planning in the same MVCC snapshot, never a
        # group-by over the workspace's whole jobs slice.
        with self._connect_read() as conn:
            rows = conn.execute(
                "with counts as ("
                " select status, cnt from workspace_job_status_counts where workspace_id=%s"
                " union all"
                " select status, delta as cnt from workspace_job_status_count_deltas"
                " where workspace_id=%s), internal_planning as ("
                " select jobs.status, count(*) as cnt from jobs"
                " join runs on runs.id=jobs.run_id"
                " where jobs.workspace_id=%s and runs.source_kind='run_expansion_planning'"
                " group by jobs.status)"
                " select status, sum(cnt) as cnt from ("
                " select status, cnt from counts union all select status, -cnt from internal_planning"
                ") visible_counts group by status having sum(cnt)<>0",
                (workspace_id, workspace_id, workspace_id),
            )
            return _fold_job_status_counts(rows)

    def count_internal_planning_jobs_by_status(self, workspace_id: str) -> dict[str, int]:
        """Internal complement that restores the raw scheduler backlog."""
        rows = job_visibility.internal_planning_job_status_rows(self, workspace_id)
        return _fold_job_status_counts(rows)

    def count_workspace_job_nodes_by_status(
        self, workspace_id: str, workflow_key: str
    ) -> dict[str, dict[str, int]]:
        # Reads the trigger-maintained counter base plus its normally tiny
        # pending delta tail (DB-JOB-NODE-STATUS-COUNTS-001, v88 #690) and
        # subtracts internal planning nodes in the same MVCC snapshot, never a
        # join+group-by over the workspace's whole job_nodes ⋈ jobs slice.
        result: dict[str, dict[str, int]] = {}
        with self._connect_read() as conn:
            rows = conn.execute(
                "with counts as ("
                " select node_key, status, cnt from workspace_job_node_status_counts"
                " where workspace_id=%s"
                " union all"
                " select node_key, status, delta as cnt"
                " from workspace_job_node_status_count_deltas where workspace_id=%s),"
                " internal_planning as ("
                " select job_nodes.node_key, job_nodes.status, count(*) as cnt from job_nodes"
                " join jobs on jobs.id=job_nodes.job_id join runs on runs.id=jobs.run_id"
                " where jobs.workspace_id=%s and runs.source_kind='run_expansion_planning'"
                " group by job_nodes.node_key, job_nodes.status)"
                " select node_key, status, sum(cnt) as cnt from ("
                " select node_key, status, cnt from counts"
                " union all select node_key, status, -cnt from internal_planning"
                ") visible_counts group by node_key, status having sum(cnt)<>0",
                (workspace_id, workspace_id, workspace_id),
            )
            for row in rows:
                node_counts = result.setdefault(row["node_key"], {})
                node_counts[row["status"]] = int(row["cnt"])
        return result
