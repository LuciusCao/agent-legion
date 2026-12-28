from __future__ import annotations

import json

import psycopg
import pytest

from server.app.db.migration_registry import MIGRATIONS
from server.app.db.schema import SCHEMA_VERSION, init_db
from tests.db.package_lifecycle.lifecycle_testlib import rewind_v127


def _workspace(job_db, workspace_id: str) -> None:
    if job_db.get_workspace(workspace_id) is None:
        job_db.create_workspace(workspace_id)


def _insert_historical_share(
    conn,
    share_id: str,
    *,
    source: str = "lifecycle-source",
    package_id: int = 41,
    target: str = "lifecycle-target",
    status: str = "ready",
) -> None:
    conn.execute(
        """
        insert into package_shares(
          id, source_workspace_id, source_package_id, target_workspace_id,
          idempotency_key, request_hash, package_manifest_hash, status, receipt_json
        ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            share_id,
            source,
            package_id,
            target,
            f"key-{share_id}",
            f"request-{share_id}",
            "a" * 64,
            status,
            json.dumps({"receipt": share_id}, sort_keys=True),
        ),
    )


def _rewind_v122(conn) -> None:
    rewind_v127(conn)
    conn.execute("drop table if exists package_share_lifecycle_operations")
    conn.execute("alter table package_shares drop column if exists target_id")
    conn.execute("alter table package_shares drop column if exists target_generation")
    conn.execute("drop table if exists package_share_targets")
    conn.execute("delete from schema_migrations where version >= 122")


def test_v122_fresh_schema_separates_target_authorization_from_copy_receipt(job_db) -> None:
    assert SCHEMA_VERSION == 128
    assert (MIGRATIONS[-1].version, MIGRATIONS[-1].name) == (
        128,
        "reporting_candidate_indexes",
    )
    _workspace(job_db, "lifecycle-target")
    with job_db.write() as conn:
        conn.execute(
            """
            insert into package_share_targets(
              id, source_workspace_id, source_package_id, workspace_id
            ) values ('target-1', 'removed-source', 41, 'lifecycle-target')
            """
        )
        conn.execute(
            """
            insert into package_shares(
              id, source_workspace_id, source_package_id, target_workspace_id,
              idempotency_key, request_hash, package_manifest_hash, status,
              receipt_json, target_id, target_generation
            ) values (
              'share-1', 'removed-source', 41, 'lifecycle-target', 'key-1', 'request-1',
              %s, 'ready', '{"manifest_material_id":"manifest-1"}', 'target-1', 1
            )
            """,
            ("a" * 64,),
        )
        conn.execute(
            "update package_share_targets set status='revoked', generation=2,"
            " revoked_by='user:editor', revoked_at=current_timestamp where id='target-1'"
        )
        share = conn.execute(
            "select status, receipt_json, target_generation from package_shares where id='share-1'"
        ).fetchone()
    assert share["status"] == "ready"
    assert share["target_generation"] == 1
    assert json.loads(share["receipt_json"]) == {"manifest_material_id": "manifest-1"}

    with (
        pytest.raises(psycopg.DatabaseError, match="generation cannot move backwards"),
        job_db.write() as conn,
    ):
        conn.execute("update package_share_targets set generation=1 where id='target-1'")
    with (
        pytest.raises(psycopg.DatabaseError, match="target identity is immutable"),
        job_db.write() as conn,
    ):
        conn.execute("update package_shares set target_generation=3 where id='share-1'")
    with job_db.write() as conn:
        conn.execute(
            "update package_share_targets set status='active', generation=3 where id='target-1'"
        )
        target = conn.execute(
            "select status, generation, revoked_by from package_share_targets where id='target-1'"
        ).fetchone()
        share = conn.execute(
            "select status, target_generation from package_shares where id='share-1'"
        ).fetchone()
    assert target["status"] == "active"
    assert target["generation"] == 3
    assert target["revoked_by"] == "user:editor"
    assert share["status"] == "ready"
    assert share["target_generation"] == 1


@pytest.mark.fresh_schema
def test_v122_backfill_shares_one_stable_target_and_preserves_every_receipt(job_db) -> None:
    _workspace(job_db, "lifecycle-source")
    _workspace(job_db, "lifecycle-target")
    _workspace(job_db, "lifecycle-other-target")
    with job_db.write() as conn:
        _rewind_v122(conn)
        _insert_historical_share(conn, "share-ready-a")
        _insert_historical_share(conn, "share-ready-b", status="failed")
        _insert_historical_share(conn, "share-copying", status="copying")
        _insert_historical_share(
            conn,
            "share-other-target",
            target="lifecycle-other-target",
            package_id=41,
        )
        before = conn.execute(
            "select id, status, receipt_json, generation from package_shares order by id"
        ).fetchall()

    init_db(job_db.dsn_identity)
    init_db(job_db.dsn_identity)

    with job_db.read() as conn:
        targets = conn.execute(
            "select * from package_share_targets order by workspace_id"
        ).fetchall()
        shares = conn.execute(
            "select id, status, receipt_json, generation, target_id, target_generation"
            " from package_shares order by id"
        ).fetchall()
        operations = conn.execute(
            "select count(*) as n from package_share_lifecycle_operations"
        ).fetchone()
        migration = conn.execute("select name from schema_migrations where version=122").fetchone()
    assert migration["name"] == "package_share_lifecycle"
    assert len(targets) == 2
    assert all(row["generation"] == 1 and row["status"] == "active" for row in targets)
    target_ids = {str(row["workspace_id"]): str(row["id"]) for row in targets}
    assert len(set(target_ids.values())) == 2
    assert operations["n"] == 0
    assert [dict(row) for row in shares] == [
        {
            "id": str(before_row["id"]),
            "status": str(before_row["status"]),
            "receipt_json": str(before_row["receipt_json"]),
            "generation": int(before_row["generation"]),
            "target_id": target_ids[
                "lifecycle-other-target"
                if str(before_row["id"]) == "share-other-target"
                else "lifecycle-target"
            ],
            "target_generation": 1,
        }
        for before_row in before
    ]

    with (
        pytest.raises(psycopg.DatabaseError, match="receipt is immutable"),
        job_db.write() as conn,
    ):
        conn.execute("update package_shares set receipt_json='{}' where id='share-ready-a'")
