"""Schema v124 (#1696): indexed candidate probes for object-reference roots."""

from __future__ import annotations

from typing import Any

_DDL = """
create index if not exists idx_job_artifacts_storage_key
  on job_artifacts(storage_key);
create index if not exists idx_materials_storage_key
  on materials(storage_key);
create index if not exists idx_shared_resource_files_storage_key
  on shared_resource_files(storage_key);
create index if not exists idx_shared_resource_files_source_storage_key
  on shared_resource_files(source_storage_key);
create index if not exists idx_release_package_items_pending_source_storage_key
  on release_package_items(source_storage_key) where status='pending';
create index if not exists idx_package_share_items_source_storage_key
  on package_share_items(source_storage_key);
"""


def migrate_object_reference_roots(conn: Any) -> None:
    conn.execute(_DDL)
