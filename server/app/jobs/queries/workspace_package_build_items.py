"""Build-token and tombstone guarded release-package job mutations."""

from __future__ import annotations

from typing import Any

from server.app.jobs.queries.connection import ConnectionQueriesMixin


def _one(row: Any) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


class WorkspacePackageBuildItemQueriesMixin(ConnectionQueriesMixin):
    def start_release_package_job(
        self, package_job_id: str, build_token: str
    ) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                update release_package_jobs j set status='building', updated_at=current_timestamp
                where j.id=%s and j.status in ('pending', 'building')
                  and exists (
                    select 1 from workspace_packages p
                    where p.id=j.package_id and p.build_token=%s and p.status='building'
                    and p.tombstoned_at is null
                  )
                returning j.*
                """,
                (package_job_id, build_token),
            ).fetchone()
        return _one(row)

    def mark_release_package_item_ready(
        self, item_id: str, build_token: str, *, content_hash: str, size_bytes: int
    ) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                update release_package_items i
                set status='ready', content_hash=%s, size_bytes=%s,
                    reason_code=null, message=null, updated_at=current_timestamp
                where i.id=%s and i.status='pending'
                  and exists (
                    select 1 from workspace_packages p
                    where p.id=i.package_id and p.build_token=%s and p.status='building'
                    and p.tombstoned_at is null
                  )
                returning i.*
                """,
                (content_hash, size_bytes, item_id, build_token),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "select i.* from release_package_items i"
                    " join workspace_packages p on p.id=i.package_id"
                    " where i.id=%s and i.status='ready' and p.tombstoned_at is null",
                    (item_id,),
                ).fetchone()
        return _one(row)

    def succeed_release_package_job(
        self, package_job_id: str, build_token: str
    ) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                update release_package_jobs j
                set status='succeeded', reason_code=null, message=null, updated_at=current_timestamp
                where j.id=%s and j.status in ('pending', 'building')
                  and not exists (
                    select 1 from release_package_items i
                    where i.package_job_id=j.id and i.status<>'ready'
                  )
                  and exists (
                    select 1 from workspace_packages p
                    where p.id=j.package_id and p.build_token=%s and p.status='building'
                    and p.tombstoned_at is null
                  )
                returning j.*
                """,
                (package_job_id, build_token),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "select j.* from release_package_jobs j"
                    " join workspace_packages p on p.id=j.package_id"
                    " where j.id=%s and j.status='succeeded' and p.tombstoned_at is null",
                    (package_job_id,),
                ).fetchone()
        return _one(row)

    def fail_release_package_job(
        self,
        package_job_id: str,
        build_token: str,
        *,
        reason_code: str,
        message: str,
        require_building: bool = True,
    ) -> dict[str, Any] | None:
        """Fail the whole job and unpublish every item in one transaction."""
        statuses = (
            "('pending', 'building')"
            if require_building
            else "('pending', 'building', 'succeeded')"
        )
        with self.connect() as conn:
            row = conn.execute(
                f"""
                update release_package_jobs j
                set status='failed', reason_code=%s, message=%s, updated_at=current_timestamp
                where j.id=%s and j.status in {statuses}
                  and exists (
                    select 1 from workspace_packages p
                    where p.id=j.package_id and p.build_token=%s and p.status='building'
                    and p.tombstoned_at is null
                  )
                returning j.*
                """,
                (reason_code, message[:1000], package_job_id, build_token),
            ).fetchone()
            if row is not None:
                conn.execute(
                    """
                    update release_package_items i
                    set status='failed', reason_code=%s, message=%s, updated_at=current_timestamp
                    where i.package_job_id=%s and i.status in ('pending', 'ready')
                    """,
                    (reason_code, message[:1000], package_job_id),
                )
        return _one(row)
