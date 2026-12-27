from __future__ import annotations

import pytest

from server.app.db.migration_registry import MIGRATIONS
from server.app.db.schema import SCHEMA_VERSION, init_db
from tests.db.package_lifecycle.lifecycle_testlib import rewind_v127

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
    assert SCHEMA_VERSION == 129
    assert (MIGRATIONS[-1].version, MIGRATIONS[-1].name) == (129, "node_memo_events")
    with job_db.read() as conn:
        assert _indexes(conn) == INDEXES

    with job_db.write() as conn:
        rewind_v127(conn)
        for index in sorted(INDEXES):
            conn.execute(f"drop index if exists {index}")
        conn.execute("drop table if exists node_memo_object_refs")
        conn.execute("drop table if exists node_memo_entries")
        conn.execute("alter table workspace_secrets drop column if exists revision")
        conn.execute("alter table instance_secrets drop column if exists revision")
        conn.execute("delete from schema_migrations where version >= 124")
        assert _indexes(conn) == set()

    init_db(job_db.dsn_identity)
    init_db(job_db.dsn_identity)

    with job_db.read() as conn:
        assert _indexes(conn) == INDEXES
        applied = conn.execute(
            "select version, name from schema_migrations where version >= 124 order by version"
        ).fetchall()
    assert [(row["version"], row["name"]) for row in applied] == [
        (124, "object_reference_roots"),
        (125, "artifact_ref_release"),
        (126, "node_memo_foundation"),
        (127, "package_physical_lifecycle"),
        (128, "reporting_candidate_indexes"),
        (129, "node_memo_events"),
    ]
