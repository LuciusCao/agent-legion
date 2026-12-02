from __future__ import annotations

import pytest

from server.app.db.schema import SCHEMA_VERSION, init_db


def test_v111_adds_internal_planning_and_lineage_without_run_plan(job_db) -> None:
    assert SCHEMA_VERSION == 111
    with job_db.read() as conn:
        tables = {
            row["table_name"]
            for row in conn.execute(
                "select table_name from information_schema.tables"
                " where table_schema=current_schema() and table_name=ANY(%s)",
                (["run_batches", "run_item_sources", "run_plans"],),
            ).fetchall()
        }
        columns = {
            row["column_name"]
            for row in conn.execute(
                "select column_name from information_schema.columns"
                " where table_schema=current_schema() and table_name='run_batches'"
            ).fetchall()
        }
        migration = conn.execute("select name from schema_migrations where version=111").fetchone()
        trigger = conn.execute(
            "select tgname from pg_trigger where tgname='run_item_sources_immutable'"
        ).fetchone()
    assert tables == {"run_batches", "run_item_sources"}
    assert {
        "planning_run_id",
        "planning_job_id",
        "resume_status",
        "planning_not_before",
    } <= columns
    assert migration["name"] == "run_expansion"
    assert trigger is not None


def test_run_batch_accepts_expansion_states(job_db) -> None:
    workspace = job_db.create_workspace("migration-expansion")
    run = job_db.create_run(
        workspace["id"], "items", {"migration": True}, workspace_id=workspace["id"]
    )
    job_db.create_run_batch(
        run["id"],
        workspace["id"],
        {"phase": "planning"},
        0,
        "test",
        status="planning",
        planning_run_id="internal-planning-run",
    )
    batch = job_db.get_run_batch(run["id"])
    assert batch["status"] == "planning"
    assert batch["planning_run_id"] == "internal-planning-run"


@pytest.mark.fresh_schema
def test_v111_replays_after_explicit_rewind(job_db) -> None:
    with job_db.write() as conn:
        conn.execute("drop table if exists run_item_sources")
        conn.execute("delete from schema_migrations where version>=111")

    init_db(job_db.dsn_identity)

    with job_db.read() as conn:
        migration = conn.execute("select name from schema_migrations where version=111").fetchone()
        table = conn.execute(
            "select table_name from information_schema.tables"
            " where table_schema=current_schema() and table_name='run_item_sources'"
        ).fetchone()
    assert migration["name"] == "run_expansion"
    assert table is not None
