"""Bounded candidates and atomic revalidation for redundant CAS ref release (#1695).

Only recently completed jobs inside the incremental maintenance window are
eligible. The latest same-name authority row must carry the dispatch-frozen
uncompressed digest, every same-name row must agree on that digest, and a
same-node manifest row keeps the slot classified as RMW/legacy producer-owned.
The final DELETE repeats every predicate plus the exact HEAD-verified object
identity, so a candidate snapshot can never authorize a later state.
"""

from __future__ import annotations

from typing import Any

from server.app.executors._lease_control import lock_job_mutation_and_read_generation
from server.app.jobs.queries.artifact_manifest_lock import lock_artifact_manifest_jobs
from server.app.jobs.queries.connection import ConnectionQueriesMixin

_LATEST_AUTHORITY = """
    select ja.node_key as authority_node_key, ja.storage_key, ja.size_bytes,
           ja.content_hash, ja.uploaded_at
    from job_artifacts ja
    where ja.job_id=r.job_id and ja.name=r.name
    order by ja.uploaded_at desc, ja.node_key desc
    limit 1
"""

_ELIGIBLE = """
    j.status='completed'
    and j.updated_at > now() - make_interval(days => %s)
    and j.updated_at <= now() - make_interval(secs => %s)
    and not exists (
        select 1 from executor_leases l
        where l.job_id=j.id and l.status='active'
    )
    and not exists (
        select 1 from agent_execution_requests req
        where req.job_id=j.id and req.state in ('queued', 'claimed', 'reporting')
    )
    and a.content_hash=r.hash
    and not exists (
        select 1 from job_artifacts other
        where other.job_id=r.job_id and other.name=r.name
        and other.content_hash <> r.hash
    )
    and not exists (
        select 1 from job_artifacts rmw
        where rmw.job_id=r.job_id and rmw.node_key=r.node_key and rmw.name=r.name
    )
"""


class ArtifactRefReleaseQueriesMixin(ConnectionQueriesMixin):
    def list_redundant_cas_ref_candidates(
        self, *, window_days: int, grace_seconds: float, limit: int
    ) -> list[dict[str, Any]]:
        """Return at most ``limit`` refs eligible for an external HEAD proof."""
        bounded_limit = max(1, min(int(limit), 1000))
        with self._connect_read() as conn:
            rows = conn.execute(
                "select r.job_id, r.node_key, r.name, r.hash, a.*"
                " from artifact_refs r"
                " join jobs j on j.id=r.job_id"
                f" join lateral ({_LATEST_AUTHORITY}) a on true"
                f" where {_ELIGIBLE}"
                " order by j.updated_at, r.job_id, r.node_key, r.name limit %s",
                (max(1, int(window_days)), max(0.0, float(grace_seconds)), bounded_limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_redundant_cas_ref_after_head(
        self,
        candidate: dict[str, Any],
        *,
        window_days: int,
        grace_seconds: float,
    ) -> bool:
        """Delete exactly the HEAD-proven candidate if every guard still holds.

        Object storage is deliberately outside this transaction. The matching
        manifest row is a registered permanent ObjectReferenceRoot. The shared
        job-mutation → artifact-manifest lock order closes the statement-snapshot
        gap before the exact storage key/size/hash and lifecycle revalidation.
        """
        with self.write() as conn:
            job_id = str(candidate["job_id"])
            if lock_job_mutation_and_read_generation(conn, job_id) is None:
                return False
            lock_artifact_manifest_jobs(conn, [job_id])
            deleted = conn.execute(
                "delete from artifact_refs as r"
                " where r.job_id=%s and r.node_key=%s and r.name=%s and r.hash=%s"
                " and exists ("
                " select 1 from jobs j"
                f" join lateral ({_LATEST_AUTHORITY}) a on true"
                " where j.id=r.job_id"
                " and a.storage_key=%s and a.size_bytes=%s and a.content_hash=%s"
                f" and {_ELIGIBLE}"
                " )",
                (
                    str(candidate["job_id"]),
                    str(candidate["node_key"]),
                    str(candidate["name"]),
                    str(candidate["hash"]),
                    str(candidate["storage_key"]),
                    int(candidate["size_bytes"]),
                    str(candidate["content_hash"]),
                    max(1, int(window_days)),
                    max(0.0, float(grace_seconds)),
                ),
            )
        return deleted.rowcount > 0
