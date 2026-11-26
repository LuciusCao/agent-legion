"""Frozen release-package job/item reads and build-guarded mutations (#120)."""

from __future__ import annotations

import json
import uuid
from typing import Any

import server.app.jobs.queries.release_package_source_freeze as source_freeze
from server.app.jobs.queries.connection import ConnectionQueriesMixin


def _one(row: Any) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


class WorkspacePackageItemQueriesMixin(ConnectionQueriesMixin):
    """Adjunct mixed into WorkspacePackageQueriesMixin; no public SQL escapes."""

    def list_release_artifact_rows(
        self, workspace_id: str, job_ids: list[str]
    ) -> list[dict[str, Any]]:
        with self._connect_read() as conn:
            return source_freeze.list_release_artifact_rows_tx(conn, workspace_id, job_ids)

    def release_package_storage_keys(self, package_id: int) -> list[str]:
        with self._connect_read() as conn:
            rows = conn.execute(
                "select storage_key from release_package_items where package_id=%s order by seq",
                (package_id,),
            ).fetchall()
        return [str(row["storage_key"]) for row in rows]

    def release_package_storage_keys(self, package_id: int) -> list[str]:
        with self._connect_read() as conn:
            rows = conn.execute(
                "select storage_key from release_package_items where package_id=%s order by seq",
                (package_id,),
            ).fetchall()
        return [str(row["storage_key"]) for row in rows]

    def list_release_package_jobs_page(
        self, package_id: int, *, limit: int, after_seq: int | None = None
    ) -> list[dict[str, Any]]:
        where = "package_id=%s"
        params: list[Any] = [package_id]
        if after_seq is not None:
            where += " and seq>%s"
            params.append(after_seq)
        params.append(limit)
        with self._connect_read() as conn:
            rows = conn.execute(
                f"select * from release_package_jobs where {where} order by seq limit %s",
                tuple(params),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_release_package_jobs(self, package_id: int) -> list[dict[str, Any]]:
        with self._connect_read() as conn:
            rows = conn.execute(
                "select * from release_package_jobs where package_id=%s order by seq",
                (package_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_release_package_job(self, package_id: int, job_id: str) -> dict[str, Any] | None:
        with self._connect_read() as conn:
            row = conn.execute(
                "select * from release_package_jobs where package_id=%s and job_id=%s",
                (package_id, job_id),
            ).fetchone()
        return _one(row)

    def list_release_package_items_page(
        self, package_id: int, *, limit: int, after_seq: int | None = None
    ) -> list[dict[str, Any]]:
        where = "package_id=%s"
        params: list[Any] = [package_id]
        if after_seq is not None:
            where += " and seq>%s"
            params.append(after_seq)
        params.append(limit)
        with self._connect_read() as conn:
            rows = conn.execute(
                f"select * from release_package_items where {where} order by seq limit %s",
                tuple(params),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_release_package_items(
        self, package_id: int, *, ready_only: bool = False
    ) -> list[dict[str, Any]]:
        predicate = " and status='ready'" if ready_only else ""
        with self._connect_read() as conn:
            rows = conn.execute(
                f"select * from release_package_items where package_id=%s{predicate} order by seq",
                (package_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_release_package_job_items(self, package_job_id: str) -> list[dict[str, Any]]:
        with self._connect_read() as conn:
            rows = conn.execute(
                "select * from release_package_items where package_job_id=%s order by seq",
                (package_job_id,),
            ).fetchall()
        return [dict(row) for row in rows]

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
                  )
                returning i.*
                """,
                (content_hash, size_bytes, item_id, build_token),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "select * from release_package_items where id=%s and status='ready'",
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
                  )
                returning j.*
                """,
                (package_job_id, build_token),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "select * from release_package_jobs where id=%s and status='succeeded'",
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

    def release_package_counts(self, package_id: int) -> dict[str, int]:
        with self._connect_read() as conn:
            rows = conn.execute(
                "select status, count(*) as n from release_package_jobs"
                " where package_id=%s group by status",
                (package_id,),
            ).fetchall()
        return {str(row["status"]): int(row["n"]) for row in rows}

    def get_release_package_job_by_id(self, package_job_id: str) -> dict[str, Any] | None:
        with self._connect_read() as conn:
            row = conn.execute(
                "select * from release_package_jobs where id=%s", (package_job_id,)
            ).fetchone()
        return _one(row)

    def create_release_package_intent(
        self,
        *,
        workspace_id: str,
        idempotency_key: str,
        request_hash: str,
        manifest: dict[str, Any],
        jobs: list[dict[str, Any]],
        items: list[dict[str, Any]],
        created_by: str,
        source_jobs: list[dict[str, Any]],
        source_artifact_rows: list[dict[str, Any]],
        retry_of_package_id: int | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Insert one complete frozen selection, or return the idempotent winner."""
        with self.connect() as conn:
            conn.execute(
                "select pg_advisory_xact_lock(hashtext('release-package-create:' || %s || ':' || %s))",
                (workspace_id, idempotency_key),
            )
            existing = conn.execute(
                "select * from workspace_packages where workspace_id=%s and idempotency_key=%s",
                (workspace_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                return dict(existing), False
            source_freeze.revalidate_release_package_sources(
                conn,
                workspace_id,
                [str(job["job_id"]) for job in jobs],
                expected_jobs=source_jobs,
                expected_artifact_rows=source_artifact_rows,
            )
            row = conn.execute(
                """
                insert into workspace_packages(
                  workspace_id, path, name, job_count, size_bytes, locked, kind, status,
                  idempotency_key, request_hash, release_manifest_id, release_manifest_revision,
                  release_manifest_hash, release_manifest_json, created_by, failed_count,
                  retry_of_package_id
                ) values (%s, '', %s, %s, 0, 0, 'immutable', 'queued',
                  %s, %s, %s, %s, %s, %s, %s, %s, %s)
                returning *
                """,
                (
                    workspace_id,
                    f"批次 ({len(jobs)}个任务)",
                    len(jobs),
                    idempotency_key,
                    request_hash,
                    str(manifest.get("id") or ""),
                    int(manifest["revision"]),
                    str(manifest["manifest_hash"]),
                    json.dumps(
                        manifest["artifact_names"], ensure_ascii=False, separators=(",", ":")
                    ),
                    created_by,
                    sum(job["status"] == "failed" for job in jobs),
                    retry_of_package_id,
                ),
            ).fetchone()
            if row is None:  # pragma: no cover - INSERT RETURNING is atomic
                raise RuntimeError("release package insert did not return a row")
            package = dict(row)
            package_id = int(package["id"])
            for job in jobs:
                conn.execute(
                    """
                    insert into release_package_jobs(
                      id, package_id, seq, job_id, source_id, workflow_revision_id,
                      workflow_definition_hash, workflow_snapshot_json, job_snapshot_json,
                      status, reason_code, message
                    ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        job["id"],
                        package_id,
                        job["seq"],
                        job["job_id"],
                        job.get("source_id", ""),
                        job.get("workflow_revision_id", ""),
                        job.get("workflow_definition_hash", ""),
                        job.get("workflow_snapshot_json", ""),
                        json.dumps(job.get("job_snapshot") or {}, default=str, sort_keys=True),
                        job["status"],
                        job.get("reason_code"),
                        job.get("message"),
                    ),
                )
            for item in items:
                item_id = uuid.uuid4().hex
                storage_key = f"release-packages/{workspace_id}/{package_id}/{item_id}/raw"
                conn.execute(
                    """
                    insert into release_package_items(
                      id, package_id, package_job_id, seq, job_id, workflow_revision_id,
                      node_key, artifact_name, artifact_version, entry_path,
                      source_storage_key, source_size_bytes, source_content_hash,
                      storage_key, status
                    ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending')
                    """,
                    (
                        item_id,
                        package_id,
                        item["package_job_id"],
                        item["seq"],
                        item["job_id"],
                        item.get("workflow_revision_id", ""),
                        item.get("node_key", ""),
                        item["artifact_name"],
                        item.get("artifact_version", ""),
                        item["entry_path"],
                        item.get("source_storage_key", ""),
                        int(item["source_size_bytes"]),
                        item.get("source_content_hash", ""),
                        storage_key,
                    ),
                )
            created = conn.execute(
                "select * from workspace_packages where id=%s", (package_id,)
            ).fetchone()
        if created is None:  # pragma: no cover - the inserting transaction cannot lose its row
            raise RuntimeError("release package intent missing after insert")
        return dict(created), True

    def get_release_package_by_idempotency(
        self, workspace_id: str, idempotency_key: str
    ) -> dict[str, Any] | None:
        with self._connect_read() as conn:
            row = conn.execute(
                "select * from workspace_packages where workspace_id=%s and idempotency_key=%s",
                (workspace_id, idempotency_key),
            ).fetchone()
        return dict(row) if row is not None else None

    def set_release_package_operation(
        self, package_id: int, operation_id: str
    ) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "update workspace_packages set operation_id=%s, updated_at=current_timestamp"
                " where id=%s and operation_id in ('', %s) returning *",
                (operation_id, package_id, operation_id),
            ).fetchone()
        return dict(row) if row is not None else None

    def claim_release_package_build(
        self, package_id: int, build_token: str, *, stale_after_seconds: int = 900
    ) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                update workspace_packages
                set status='building', build_token=%s, build_claimed_at=current_timestamp,
                    error_message='', finished_at=null, updated_at=current_timestamp
                where id=%s and kind='immutable' and status in ('queued', 'building')
                  and (build_token='' or build_token=%s or build_claimed_at <
                       current_timestamp - (%s * interval '1 second'))
                returning *
                """,
                (build_token, package_id, build_token, stale_after_seconds),
            ).fetchone()
        return dict(row) if row is not None else None

    def heartbeat_release_package_build(self, package_id: int, build_token: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "update workspace_packages set build_claimed_at=current_timestamp"
                " where id=%s and build_token=%s and status='building' returning id",
                (package_id, build_token),
            ).fetchone()
        return row is not None

    def release_release_package_build(self, package_id: int, build_token: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "update workspace_packages set build_token='', build_claimed_at=null"
                " where id=%s and build_token=%s and status='building'",
                (package_id, build_token),
            )

    def cancel_release_package(self, package_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                update workspace_packages
                set status='cancelled', build_token='', build_claimed_at=null,
                    path='', size_bytes=0, error_message='Package creation was cancelled',
                    finished_at=current_timestamp, updated_at=current_timestamp
                where id=%s and kind='immutable'
                  and status in ('queued', 'building', 'ready', 'ready_with_failures')
                returning *
                """,
                (package_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def fail_release_package(self, package_id: int, error_message: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "update workspace_packages p set status='failed', build_token='',"
                " build_claimed_at=null, path='', size_bytes=0, error_message=%s,"
                " finished_at=current_timestamp, updated_at=current_timestamp"
                " where p.id=%s and p.kind='immutable' and ("
                " p.status in ('queued', 'building') or ("
                " p.status in ('ready', 'ready_with_failures') and p.operation_id<>''"
                " and not exists (select 1 from job_batch_operations o"
                " where o.id=p.operation_id and o.status='completed')))",
                (error_message[:1000], package_id),
            )

    def clear_unsuccessful_package_operation_output(self, operation_id: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "update job_batch_operations set output_json='{}' where id=%s and status in ('cancelled', 'failed')",
                (operation_id,),
            )

    def finalize_release_package(
        self,
        package_id: int,
        build_token: str,
        *,
        status: str,
        package_manifest_hash: str,
        path: str,
        size_bytes: int,
        succeeded_count: int,
        failed_count: int,
        error_message: str = "",
    ) -> dict[str, Any] | None:
        if status not in {"ready", "ready_with_failures", "failed"}:
            raise ValueError(f"invalid terminal release package status: {status}")
        with self.connect() as conn:
            row = conn.execute(
                """
                update workspace_packages p
                set status=%s, package_manifest_hash=%s, path=%s, size_bytes=%s,
                    job_count=%s, succeeded_count=%s, failed_count=%s, error_message=%s,
                    build_token='', build_claimed_at=null, finished_at=current_timestamp,
                    updated_at=current_timestamp
                where p.id=%s and p.build_token=%s and p.status='building'
                  and (p.operation_id='' or exists (
                    select 1 from job_batch_operations o
                    where o.id=p.operation_id and o.status<>'cancelled'
                  ))
                returning p.*
                """,
                (
                    status,
                    package_manifest_hash,
                    path,
                    size_bytes,
                    succeeded_count,
                    succeeded_count,
                    failed_count,
                    error_message,
                    package_id,
                    build_token,
                ),
            ).fetchone()
        return dict(row) if row is not None else None
