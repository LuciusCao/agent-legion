"""Read-only target publication state for memo-hit reconciliation."""

from __future__ import annotations

from typing import Any

from server.app.jobs.queries.connection import ConnectionQueriesMixin


class NodeMemoPublicationQueriesMixin(ConnectionQueriesMixin):
    def read_node_memo_publication(
        self, job_id: str, node_key: str, target_keys: list[str]
    ) -> dict[str, Any] | None:
        """Read one target's current generation, run and attempt-owned rows."""
        with self._connect_read() as conn:
            target = conn.execute(
                "select j.execution_generation, n.status as node_status from jobs j"
                " join job_nodes n on n.job_id=j.id and n.node_key=%s where j.id=%s",
                (node_key, job_id),
            ).fetchone()
            if target is None:
                return None
            run = conn.execute(
                "select config_snapshot_json, execution_generation from node_runs"
                " where job_id=%s and node_key=%s order by id desc limit 1",
                (job_id, node_key),
            ).fetchone()
            rows = conn.execute(
                "select storage_key from job_artifacts"
                " where job_id=%s and node_key=%s and storage_key=any(%s)",
                (job_id, node_key, target_keys),
            ).fetchall()
        return {
            "execution_generation": int(target["execution_generation"]),
            "node_status": str(target["node_status"]),
            "run": dict(run) if run is not None else None,
            "storage_keys": {str(row["storage_key"]) for row in rows},
        }
