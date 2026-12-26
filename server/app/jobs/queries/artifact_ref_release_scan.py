"""Recent-job keyset scanning for redundant CAS ref release (#1695 R1).

Jobs, per-job lateral refs and the global ref page are limited before
latest-manifest and anti-join evaluation. The page also carries ineligible rows
so its last scanned ref can advance a durable cursor; only a genuinely empty
page completes (and later resets) the cycle.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from server.app.jobs.queries.connection import ConnectionQueriesMixin

_SCAN_SQL = """
with recent_jobs as materialized (
    select j.id, j.updated_at
    from jobs j
    where j.status='completed'
    and j.updated_at > %s::timestamptz - make_interval(days => %s)
    and j.updated_at <= %s::timestamptz - make_interval(secs => %s)
    and exists (
        select 1 from artifact_refs ar
        where ar.job_id=j.id
        and (%s = false or j.id <> %s or (ar.node_key, ar.name) > (%s, %s))
    )
    and (
        %s = false
        or j.updated_at > %s::timestamptz
        or (j.updated_at = %s::timestamptz and j.id >= %s)
    )
    order by j.updated_at, j.id
    limit %s
),
scanned_refs as materialized (
    select r.job_id, r.node_key, r.name, r.hash, j.updated_at as job_updated_at
    from recent_jobs j
    join lateral (
        select ar.job_id, ar.node_key, ar.name, ar.hash
        from artifact_refs ar
        where ar.job_id=j.id
        and (%s = false or j.id <> %s or (ar.node_key, ar.name) > (%s, %s))
        order by ar.node_key, ar.name
        limit %s
    ) r on true
    order by j.updated_at, j.id, r.node_key, r.name
    limit %s
)
select r.job_id, r.node_key, r.name, r.hash, r.job_updated_at,
       a.authority_node_key, a.storage_key, a.size_bytes, a.content_hash, a.uploaded_at,
       coalesce(
           a.content_hash = r.hash
           and not exists (
               select 1 from executor_leases l
               where l.job_id=r.job_id and l.status='active'
           )
           and not exists (
               select 1 from agent_execution_requests req
               where req.job_id=r.job_id and req.state in ('queued', 'claimed', 'reporting')
           )
           and not exists (
               select 1 from job_artifacts other
               where other.job_id=r.job_id and other.name=r.name
               and other.content_hash <> r.hash
           )
           and not exists (
               select 1 from job_artifacts rmw
               where rmw.job_id=r.job_id and rmw.node_key=r.node_key and rmw.name=r.name
           ),
           false
       ) as eligible
from scanned_refs r
left join lateral (
    select ja.node_key as authority_node_key, ja.storage_key, ja.size_bytes,
           ja.content_hash, ja.uploaded_at
    from job_artifacts ja
    where ja.job_id=r.job_id and ja.name=r.name
    order by ja.uploaded_at desc, ja.node_key desc
    limit 1
) a on true
order by r.job_updated_at, r.job_id, r.node_key, r.name
"""


def cas_ref_release_cursor(row: dict[str, Any]) -> dict[str, Any]:
    """Serializable position after one scanned ref, whether releasable or not."""
    updated_at = row["job_updated_at"]
    return {
        "job_updated_at": updated_at.isoformat()
        if hasattr(updated_at, "isoformat")
        else str(updated_at),
        "job_id": str(row["job_id"]),
        "node_key": str(row["node_key"]),
        "name": str(row["name"]),
    }


class ArtifactRefReleaseScanQueriesMixin(ConnectionQueriesMixin):
    def scan_redundant_cas_ref_candidates(
        self,
        *,
        window_days: int,
        grace_seconds: float,
        limit: int,
        cursor: dict[str, Any],
        scan_started_at: Any = None,
    ) -> list[dict[str, Any]]:
        """Return one early-bounded page with per-row eligibility and cursor fields."""
        bounded_limit = max(1, min(int(limit), 1000))
        scan_started_at = scan_started_at or datetime.now(UTC)
        has_cursor = bool(cursor)
        with self._connect_read() as conn:
            rows = conn.execute(
                _SCAN_SQL,
                (
                    scan_started_at,
                    max(1, int(window_days)),
                    scan_started_at,
                    max(0.0, float(grace_seconds)),
                    has_cursor,
                    str(cursor.get("job_id", "")),
                    str(cursor.get("node_key", "")),
                    str(cursor.get("name", "")),
                    has_cursor,
                    cursor.get("job_updated_at", "1970-01-01T00:00:00+00:00"),
                    cursor.get("job_updated_at", "1970-01-01T00:00:00+00:00"),
                    str(cursor.get("job_id", "")),
                    bounded_limit,
                    has_cursor,
                    str(cursor.get("job_id", "")),
                    str(cursor.get("node_key", "")),
                    str(cursor.get("name", "")),
                    bounded_limit,
                    bounded_limit,
                ),
            ).fetchall()
        return [dict(row) for row in rows]
