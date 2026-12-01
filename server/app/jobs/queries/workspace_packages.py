from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from server.app.jobs.queries.job_bulk_sql import id_chunks
from server.app.jobs.queries.workspace_package_items import WorkspacePackageItemQueriesMixin


class WorkspacePackageQueriesMixin(WorkspacePackageItemQueriesMixin):
    def insert_workspace_package(
        self,
        workspace_id: str,
        path: str,
        name: str = "",
        job_count: int = 0,
        size_bytes: int = 0,
        locked: int = 0,
    ) -> int:
        with self.connect() as conn:
            cursor = conn.execute(
                """
                insert into workspace_packages(
                  workspace_id, path, name, job_count, size_bytes, locked, created_at
                )
                values (%s, %s, %s, %s, %s, %s, %s)
                returning id
                """,
                (
                    workspace_id,
                    path,
                    name,
                    job_count,
                    size_bytes,
                    locked,
                    datetime.now(UTC).isoformat(),
                ),
            )
            row = cursor.fetchone()
            if row is None:
                raise RuntimeError("workspace package insert did not return an id")
            return int(row["id"])

    def list_workspace_packages(self, workspace_id: str, limit: int = 10) -> list[dict[str, Any]]:
        with self._connect_read() as conn:
            rows = conn.execute(
                """
                select * from workspace_packages
                where workspace_id = %s
                order by created_at desc
                limit %s
                """,
                (workspace_id, limit),
            )
            return [cast(dict[str, Any], dict(row)) for row in rows]

    def get_workspace_package(self, workspace_id: str, package_id: int) -> dict[str, Any] | None:
        with self._connect_read() as conn:
            row = conn.execute(
                """
                select * from workspace_packages
                where workspace_id = %s and id = %s
                """,
                (workspace_id, package_id),
            ).fetchone()
            return dict(row) if row else None

    def update_workspace_package_name(self, workspace_id: str, package_id: int, name: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                update workspace_packages set name = %s
                where workspace_id = %s and id = %s
                """,
                (name, workspace_id, package_id),
            )

    def update_workspace_package_locked(
        self, workspace_id: str, package_id: int, locked: int
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                update workspace_packages set locked = %s
                where workspace_id = %s and id = %s
                """,
                (locked, workspace_id, package_id),
            )

    def delete_workspace_package(self, workspace_id: str, package_id: int) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                delete from workspace_packages
                where workspace_id = %s and id = %s
                """,
                (workspace_id, package_id),
            )

    def set_jobs_packed(self, job_ids: list[str], packed: int) -> None:
        # Chunk the IN list like other bulk writes (job_bulk_sql.CHUNK_ROWS):
        # a single giant parameter list is the only piece that does not scale
        # linearly when the batch cap rises (#1348).
        with self.connect() as conn:
            for chunk in id_chunks(job_ids):
                placeholders = ",".join("%s" for _ in chunk)
                conn.execute(
                    f"""
                    update jobs set packed = %s where id in ({placeholders})
                    """,
                    (packed, *chunk),
                )

    def sync_release_package_operation_results(self, package_id: int) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                update job_batch_operation_results r
                set status=case when j.status='succeeded' then 'succeeded' else 'failed' end,
                    reason_code=j.reason_code, message=j.message,
                    payload_json=json_build_object(
                      'job_id', j.job_id,
                      'status', case when j.status='succeeded' then 'succeeded' else 'failed' end,
                      'reason_code', j.reason_code, 'message', j.message
                    )
                from release_package_jobs j
                where r.op_id=(select operation_id from workspace_packages where id=%s)
                  and r.seq=j.seq and r.job_id=j.job_id and j.package_id=%s
                """,
                (package_id, package_id),
            )
