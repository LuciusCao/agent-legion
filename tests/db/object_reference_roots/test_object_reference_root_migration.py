from __future__ import annotations

import pytest

from server.app.db.migration_registry import MIGRATIONS
from server.app.db.schema import SCHEMA_VERSION, init_db

INDEXES = {
    "idx_job_artifacts_storage_key",
    "idx_materials_storage_key",
    "idx_shared_resource_files_storage_key",
    "idx_shared_resource_files_source_storage_key",
    "idx_release_package_items_pending_source_storage_key",
    "idx_package_share_items_source_storage_key",
}

pytestmark = pytest.mark.fresh_schema


def _indexes(conn) -> set[str]:
    return {
        str(row["indexname"])
        for row in conn.execute(
            "select indexname from pg_indexes where schemaname=current_schema()"
            " and indexname = any(%s)",
            (list(INDEXES),),
        ).fetchall()
    }


def test_v124_reference_root_indexes_fresh_and_rewind_upgrade(job_db) -> None:
    assert SCHEMA_VERSION == 124
    assert (MIGRATIONS[-1].version, MIGRATIONS[-1].name) == (124, "object_reference_roots")
    with job_db.read() as conn:
        assert _indexes(conn) == INDEXES

    with job_db.write() as conn:
        for index in sorted(INDEXES):
            conn.execute(f"drop index if exists {index}")
        conn.execute("delete from schema_migrations where version=124")
        assert _indexes(conn) == set()

    init_db(job_db.dsn_identity)
    init_db(job_db.dsn_identity)

    with job_db.read() as conn:
        assert _indexes(conn) == INDEXES
        applied = conn.execute("select name from schema_migrations where version=124").fetchone()
    assert applied is not None and applied["name"] == "object_reference_roots"
