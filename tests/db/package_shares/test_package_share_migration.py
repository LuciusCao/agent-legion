from __future__ import annotations

import psycopg
import pytest

from server.app.db.schema import SCHEMA_VERSION, init_db


def test_v110_schema_contains_share_receipt_items_and_generic_provenance(job_db) -> None:
    assert SCHEMA_VERSION >= 110
    with job_db.read() as conn:
        tables = {
            row["table_name"]
            for row in conn.execute(
                "select table_name from information_schema.tables"
                " where table_schema=current_schema() and table_name=ANY(%s)",
                (["package_shares", "package_share_items", "material_provenances"],),
            ).fetchall()
        }
        migration = conn.execute("select name from schema_migrations where version=110").fetchone()
    assert tables == {"package_shares", "package_share_items", "material_provenances"}
    assert migration["name"] == "package_shares"


@pytest.mark.fresh_schema
def test_v109_upgrade_replays_v110_after_explicit_rewind(job_db) -> None:
    with job_db.write() as conn:
        conn.execute("drop table if exists material_provenances")
        conn.execute("drop table if exists package_share_items")
        conn.execute("drop table if exists package_shares")
        conn.execute("drop function if exists package_share_identity_immutable()")
        conn.execute("delete from schema_migrations where version >= 110")

    init_db(job_db.dsn_identity)

    with job_db.read() as conn:
        migration = conn.execute("select name from schema_migrations where version=110").fetchone()
        trigger = conn.execute(
            "select tgname from pg_trigger where tgname='package_shares_identity_immutable'"
        ).fetchone()
    assert migration["name"] == "package_shares"
    assert trigger is not None


def test_share_identity_generation_and_ready_receipt_are_immutable(job_db) -> None:
    job_db.create_workspace("share-migration-target")
    with job_db.write() as conn:
        conn.execute(
            "insert into package_share_targets(id, source_workspace_id, source_package_id,"
            " workspace_id) values ('share-target', 'removed-source', 123,"
            " 'share-migration-target')"
        )
        conn.execute(
            "insert into package_shares(id, source_workspace_id, source_package_id,"
            " target_workspace_id, idempotency_key, request_hash, package_manifest_hash,"
            " status, target_id, target_generation) values ('share-migration', 'removed-source', 123,"
            " 'share-migration-target', 'key', 'request', 'package', 'copying',"
            " 'share-target', 1)"
        )
    with (
        pytest.raises(psycopg.DatabaseError, match="identity is immutable"),
        job_db.write() as conn,
    ):
        conn.execute("update package_shares set source_package_id=456 where id='share-migration'")
    with job_db.write() as conn:
        conn.execute(
            "update package_shares set status='ready', receipt_json='{\"ok\":true}'"
            " where id='share-migration'"
        )
    with pytest.raises(psycopg.DatabaseError, match="receipt is immutable"), job_db.write() as conn:
        conn.execute(
            "update package_shares set status='failed', generation=2 where id='share-migration'"
        )
    with job_db.read() as conn:
        row = conn.execute("select status, generation from package_shares").fetchone()
    assert row["status"] == "ready"
    assert row["generation"] == 1
