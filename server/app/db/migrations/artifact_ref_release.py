"""Schema v125 (#1695): recent-job keyset scans for redundant CAS ref release."""

from __future__ import annotations

from typing import Any

from server.app.db.migration_entry import SchemaMigration
from server.app.db.migrations import object_reference_roots

_DDL = """
create index if not exists idx_jobs_completed_updated_at_id
  on jobs(updated_at, id) where status='completed';
create index if not exists idx_job_artifacts_job_name_uploaded
  on job_artifacts(job_id, name, uploaded_at desc, node_key desc);
"""


def migrate_artifact_ref_release(conn: Any) -> None:
    conn.execute(_DDL)


ARTIFACT_REF_MIGRATIONS = (
    SchemaMigration(
        124, "object_reference_roots", object_reference_roots.migrate_object_reference_roots
    ),
    SchemaMigration(125, "artifact_ref_release", migrate_artifact_ref_release),
)
