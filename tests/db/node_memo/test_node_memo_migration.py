from __future__ import annotations

from uuid import UUID

import pytest

from server.app.db.migration_registry import MIGRATIONS
from server.app.db.migrations.node_memo_foundation import migrate_node_memo_foundation
from server.app.db.schema import SCHEMA_VERSION, init_db
from tests.db.package_lifecycle.lifecycle_testlib import rewind_v127

pytestmark = pytest.mark.fresh_schema


def _rewind_and_seed(job_db) -> None:
    with job_db.write() as conn:
        conn.execute("drop table if exists node_memo_events")
        conn.execute("drop index if exists idx_jobs_id_workspace")
        conn.execute("drop index if exists idx_node_runs_id_job_node_generation")
        conn.execute("delete from schema_migrations where version >= 128")
        rewind_v127(conn)
        conn.execute("drop table if exists node_memo_object_refs")
        conn.execute("drop table if exists node_memo_entries")
        conn.execute("alter table workspace_secrets drop column if exists revision")
        conn.execute("alter table instance_secrets drop column if exists revision")
        conn.execute("delete from schema_migrations where version=126")
        conn.execute(
            "insert into workspaces(id, name) values ('memo-mig-a', 'A'), ('memo-mig-b', 'B')"
        )
        conn.execute(
            "insert into workspace_secrets(workspace_id, name, ciphertext) values"
            " ('memo-mig-a', 'shared-name', 'cipher-a'), ('memo-mig-b', 'shared-name', 'cipher-b')"
        )
        conn.execute(
            "insert into instance_secrets(name, ciphertext) values ('instance-token', 'cipher-i')"
        )


def _historical_ciphertexts(job_db) -> dict[str, str]:
    with job_db.read() as conn:
        rows = conn.execute(
            "select workspace_id, name, ciphertext from workspace_secrets order by workspace_id"
        ).fetchall()
        instance = conn.execute(
            "select ciphertext from instance_secrets where name='instance-token'"
        ).fetchone()
    return {str(row["workspace_id"]): str(row["ciphertext"]) for row in rows} | {
        "instance": str(instance["ciphertext"])
    }


def test_v126_fresh_and_existing_upgrade_backfill_random_revisions(job_db) -> None:
    assert SCHEMA_VERSION == 129
    assert (MIGRATIONS[-1].version, MIGRATIONS[-1].name) == (129, "node_memo_events")
    with job_db.read() as conn:
        assert (
            conn.execute("select to_regclass('node_memo_entries') as table").fetchone()["table"]
            is not None
        )

    _rewind_and_seed(job_db)
    before = _historical_ciphertexts(job_db)
    init_db(job_db.dsn_identity)
    init_db(job_db.dsn_identity)

    with job_db.read() as conn:
        workspace_rows = conn.execute(
            "select workspace_id, ciphertext, revision from workspace_secrets order by workspace_id"
        ).fetchall()
        instance = conn.execute(
            "select ciphertext, revision from instance_secrets where name='instance-token'"
        ).fetchone()
        migration = conn.execute("select name from schema_migrations where version=126").fetchone()
        artifact_migration = conn.execute(
            "select name from schema_migrations where version=125"
        ).fetchone()
        artifact_index = conn.execute(
            "select to_regclass('idx_jobs_completed_updated_at_id') as index"
        ).fetchone()
    revisions = [UUID(str(row["revision"])) for row in workspace_rows]
    assert len(set(revisions)) == 2
    assert UUID(str(instance["revision"]))
    assert {str(row["workspace_id"]): str(row["ciphertext"]) for row in workspace_rows} | {
        "instance": str(instance["ciphertext"])
    } == before
    assert migration["name"] == "node_memo_foundation"
    assert artifact_migration["name"] == "artifact_ref_release"
    assert artifact_index["index"] is not None


def test_v126_failed_upgrade_rolls_back_every_ddl_and_preserves_history(job_db) -> None:
    _rewind_and_seed(job_db)
    before = _historical_ciphertexts(job_db)

    with pytest.raises(RuntimeError, match="injected migration failure"), job_db.write() as conn:
        migrate_node_memo_foundation(conn)
        raise RuntimeError("injected migration failure")

    with job_db.read() as conn:
        assert (
            conn.execute("select to_regclass('node_memo_entries') as table").fetchone()["table"]
            is None
        )
        columns = conn.execute(
            "select table_name, column_name from information_schema.columns"
            " where table_schema=current_schema() and column_name='revision'"
            " and table_name in ('workspace_secrets', 'instance_secrets')"
        ).fetchall()
        assert columns == []
        assert conn.execute("select 1 from schema_migrations where version=126").fetchone() is None
        artifact_migration = conn.execute(
            "select name from schema_migrations where version=125"
        ).fetchone()
        assert artifact_migration["name"] == "artifact_ref_release"
    assert _historical_ciphertexts(job_db) == before

    init_db(job_db.dsn_identity)
    with job_db.read() as conn:
        assert (
            conn.execute("select to_regclass('node_memo_entries') as table").fetchone()["table"]
            is not None
        )
