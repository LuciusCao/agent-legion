"""Short ownership/manifest guard for one local job-cache eviction."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from server.app.executors._lease_control import lock_job_mutation_and_read_generation
from server.app.jobs.queries.artifact_manifest_lock import lock_artifact_manifest_jobs
from server.app.jobs.queries.connection import ConnectionQueriesMixin


class ArtifactCacheEvictionQueriesMixin(ConnectionQueriesMixin):
    @contextmanager
    def job_cache_eviction_guard(self, job_id: str, name: str) -> Iterator[list[dict] | None]:
        """Hold ownership/manifest locks for one final local-file eviction.

        ``None`` means the job vanished, is not completed, or has an active
        lease. Otherwise the current manifest rows are read on the lock-holding
        connection; no pool checkout or whole-cache scan occurs inside the guard.
        """
        with self.write() as conn:
            if lock_job_mutation_and_read_generation(conn, job_id) is None:
                yield None
                return
            lock_artifact_manifest_jobs(conn, [job_id])
            evictable = conn.execute(
                "select 1 from jobs where id=%s and status='completed'"
                " and not exists ("
                " select 1 from executor_leases l"
                " where l.job_id=jobs.id and l.status='active'"
                " )",
                (job_id,),
            ).fetchone()
            if evictable is None:
                yield None
                return
            rows = conn.execute(
                "select storage_key, size_bytes, content_hash from job_artifacts"
                " where job_id=%s and name=%s",
                (job_id, name),
            ).fetchall()
            yield [dict(row) for row in rows]
