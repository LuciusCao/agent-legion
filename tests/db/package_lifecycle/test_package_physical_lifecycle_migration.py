from __future__ import annotations

import psycopg
import pytest

from server.app.db.migration_registry import MIGRATIONS
from server.app.db.migrations.package_physical_lifecycle import (
    migrate_package_physical_lifecycle,
)
from server.app.db.schema import SCHEMA_VERSION, init_db
from tests.db.package_lifecycle.lifecycle_testlib import rewind_v127

pytestmark = pytest.mark.fresh_schema


def _seed_history(job_db) -> None:
    with job_db.write() as conn:
        conn.execute(
            "insert into workspaces(id, name) values ('package-mig-source', 'Source'),"
            " ('package-mig-target', 'Target')"
        )
        conn.execute(
            "insert into workspace_packages(workspace_id, path, kind, status, package_manifest_hash)"
            " values ('package-mig-source', '', 'immutable', 'ready', %s) returning id",
            ("a" * 64,),
        )
        package_id = int(
            conn.execute(
                "select id from workspace_packages where workspace_id='package-mig-source'"
            ).fetchone()["id"]
        )
        conn.execute(
            "insert into package_share_targets(id, source_workspace_id, source_package_id,"
            " workspace_id) values ('package-mig-target-id', 'package-mig-source', %s,"
            " 'package-mig-target')",
            (package_id,),
        )
        conn.execute(
            "insert into package_shares(id, source_workspace_id, source_package_id,"
            " target_workspace_id, idempotency_key, request_hash, package_manifest_hash,"
            " status, receipt_json, target_id, target_generation) values"
            " ('package-mig-share', 'package-mig-source', %s, 'package-mig-target', 'key',"
            " 'request', %s, 'ready', '{\"receipt\":true}', 'package-mig-target-id', 1)",
            (package_id, "a" * 64),
        )


def test_v127_fresh_upgrade_restart_preserves_history(job_db) -> None:
    assert SCHEMA_VERSION == 128
    assert (MIGRATIONS[-1].version, MIGRATIONS[-1].name) == (
        128,
        "reporting_candidate_indexes",
    )
    _seed_history(job_db)
    with job_db.read() as conn:
        before = conn.execute(
            "select id, status, receipt_json, target_generation from package_shares"
            " where id='package-mig-share'"
        ).fetchone()

    with job_db.write() as conn:
        rewind_v127(conn)
        assert (
            conn.execute("select to_regclass('package_lifecycle_operations') as table").fetchone()[
                "table"
            ]
            is None
        )
        columns = conn.execute(
            "select column_name from information_schema.columns"
            " where table_schema=current_schema() and table_name='workspace_packages'"
            " and column_name in ('tombstoned_at', 'tombstoned_by')"
        ).fetchall()
        assert columns == []

    init_db(job_db.dsn_identity)
    init_db(job_db.dsn_identity)

    with job_db.read() as conn:
        after = conn.execute(
            "select id, status, receipt_json, target_generation from package_shares"
            " where id='package-mig-share'"
        ).fetchone()
        assert dict(after) == dict(before)
        migration = conn.execute("select name from schema_migrations where version=127").fetchone()
        assert migration["name"] == "package_physical_lifecycle"
    with job_db.write() as conn:
        conn.execute(
            "update package_share_targets set status='deleted', generation=2,"
            " deleted_by='editor', deleted_at=current_timestamp where id='package-mig-target-id'"
        )
        conn.execute(
            "update workspace_packages set tombstoned_at=current_timestamp,"
            " tombstoned_by='editor' where workspace_id='package-mig-source'"
        )
    with (
        pytest.raises(psycopg.DatabaseError, match="cannot be resurrected"),
        job_db.write() as conn,
    ):
        conn.execute(
            "update workspace_packages set tombstoned_at=null"
            " where workspace_id='package-mig-source'"
        )


def test_v127_failed_upgrade_rolls_back_ddl_then_restarts(job_db) -> None:
    with job_db.write() as conn:
        rewind_v127(conn)
    with (
        pytest.raises(RuntimeError, match="injected v127 failure"),
        job_db.write() as conn,
    ):
        migrate_package_physical_lifecycle(conn)
        raise RuntimeError("injected v127 failure")

    with job_db.read() as conn:
        assert (
            conn.execute("select to_regclass('package_lifecycle_operations') as table").fetchone()[
                "table"
            ]
            is None
        )
        assert conn.execute("select 1 from schema_migrations where version=127").fetchone() is None
    init_db(job_db.dsn_identity)
    with job_db.read() as conn:
        assert (
            conn.execute("select to_regclass('package_lifecycle_operations') as table").fetchone()[
                "table"
            ]
            is not None
        )
        assert (
            conn.execute("select name from schema_migrations where version=127").fetchone()["name"]
            == "package_physical_lifecycle"
        )
