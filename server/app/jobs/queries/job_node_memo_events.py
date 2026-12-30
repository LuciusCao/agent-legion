"""Owned, aggregate operational events for the node memo read experience."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from server.app.jobs.queries.connection import ConnectionQueriesMixin


class JobNodeMemoEventQueriesMixin(ConnectionQueriesMixin):
    def record_node_memo_event(self, event: Mapping[str, Any]) -> dict[str, Any] | None:
        with self.write() as conn:
            return self.record_node_memo_event_tx(conn, event)

    @staticmethod
    def record_node_memo_event_tx(conn: Any, event: Mapping[str, Any]) -> dict[str, Any] | None:
        row = conn.execute(
            """
            insert into node_memo_events(
              id, workspace_id, job_id, node_key, execution_generation, node_run_id,
              event, reason, fingerprint_version, fingerprint_hash, node_execution_started,
              worker_claim_count, sandbox_start_count, business_external_http_count,
              cache_write_attempted
            )
            select
              %s, j.workspace_id, j.id, n.node_key, j.execution_generation, %s,
              %s, %s, %s, %s, %s, %s, %s, %s, %s
            from jobs j
            join job_nodes n on n.job_id=j.id and n.node_key=%s
            where j.id=%s and j.workspace_id=%s and j.execution_generation=%s
            on conflict(id) do update set
              occurrence_count=node_memo_events.occurrence_count+1,
              last_seen_at=current_timestamp
            returning id
            """,
            (
                event["id"],
                event.get("node_run_id"),
                event["event"],
                event["reason"],
                event.get("fingerprint_version"),
                event.get("fingerprint_hash"),
                event.get("node_execution_started"),
                event.get("worker_claim_count"),
                event.get("sandbox_start_count"),
                event.get("business_external_http_count"),
                event.get("cache_write_attempted"),
                event["node_key"],
                event["job_id"],
                event["workspace_id"],
                event["execution_generation"],
            ),
        ).fetchone()
        return dict(row) if row is not None else None

    def list_latest_job_node_memo_events(self, job_id: str) -> list[dict[str, Any]]:
        with self._connect_read() as conn:
            rows = conn.execute(
                """
                select e.*
                from job_nodes n
                join jobs j on j.id=n.job_id
                cross join lateral (
                  select e.* from node_memo_events e
                  where e.job_id=n.job_id and e.node_key=n.node_key
                    and e.execution_generation=j.execution_generation
                  order by e.last_seen_at desc, e.id desc limit 1
                ) e
                where n.job_id=%s
                  and (
                    e.event <> 'memo_cache_defer'
                    or not exists (
                      select 1 from node_runs r
                      where r.job_id=e.job_id and r.node_key=e.node_key
                        and r.execution_generation=e.execution_generation
                        and r.started_at >= e.last_seen_at
                    )
                  )
                order by n.id
                """,
                (job_id,),
            ).fetchall()
        return [dict(row) for row in rows]
