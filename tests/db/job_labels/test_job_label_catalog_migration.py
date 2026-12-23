from __future__ import annotations

from datetime import UTC, datetime

import pytest
from psycopg.errors import CheckViolation, UniqueViolation

from server.app.db.migration_registry import MIGRATIONS
from server.app.db.migrations.job_label_catalog import JOB_LABEL_PALETTE
from server.app.db.schema import SCHEMA_VERSION, init_db
from tests.postgres_support import TEST_DATABASE_URL

pytestmark = pytest.mark.fresh_schema


def _workspace(job_db, slug: str) -> str:
    return str(job_db.create_workspace(slug)["id"])


def _job(job_db, workspace_id: str, source_id: str, run_id: str = "") -> str:
    return str(
        job_db.create_job(
            workspace_id=workspace_id,
            workflow_key=workspace_id,
            source_type="question_id",
            source_id=source_id,
            run_id=run_id,
            title=source_id,
            node_keys=[],
        )["id"]
    )


def _rewind_v123(job_db) -> None:
    with job_db.write() as conn:
        conn.execute("alter table job_labels drop column if exists label_id")
        conn.execute("drop table if exists job_label_catalog")
        conn.execute("delete from schema_migrations where version >= 123")


def test_v123_catalog_shape_preserves_v121_identity_and_adds_stable_identity(job_db) -> None:
    assert SCHEMA_VERSION == 123
    assert (MIGRATIONS[-1].version, MIGRATIONS[-1].name) == (123, "job_label_catalog")
    assert JOB_LABEL_PALETTE == (
        "blue",
        "orange",
        "green",
        "purple",
        "red",
        "teal",
        "pink",
        "brown",
    )
    with job_db.read() as conn:
        catalog_columns = {
            str(row["column_name"]): str(row["data_type"])
            for row in conn.execute(
                "select column_name, data_type from information_schema.columns"
                " where table_schema=current_schema() and table_name='job_label_catalog'"
            )
        }
        constraints = [
            str(row["definition"])
            for row in conn.execute(
                "select pg_get_constraintdef(oid) as definition from pg_constraint"
                " where conrelid='job_label_catalog'::regclass"
            )
        ]
        association_constraints = [
            str(row["definition"])
            for row in conn.execute(
                "select pg_get_constraintdef(oid) as definition from pg_constraint"
                " where conrelid='job_labels'::regclass"
            )
        ]
        association_primary = conn.execute(
            "select pg_get_constraintdef(oid) as definition from pg_constraint"
            " where conrelid='job_labels'::regclass and contype='p'"
        ).fetchone()
        indexes = {
            str(row["indexname"]): str(row["indexdef"])
            for row in conn.execute(
                "select indexname, indexdef from pg_indexes"
                " where schemaname=current_schema() and tablename='job_labels'"
            )
        }
    assert catalog_columns == {
        "id": "text",
        "workspace_id": "text",
        "name": "text",
        "color": "text",
        "created_at": "timestamp with time zone",
        "updated_at": "timestamp with time zone",
    }
    assert any("UNIQUE (workspace_id, name)" in item for item in constraints)
    assert any(all(color in item for color in JOB_LABEL_PALETTE) for item in constraints)
    assert association_primary is not None
    assert association_primary["definition"] == "PRIMARY KEY (job_id, label)"
    assert "USING btree (label, job_id)" in indexes["idx_job_labels_label_job"]
    assert "USING btree (label_id, job_id)" in indexes["idx_job_labels_label_id_job"]
    assert any("UNIQUE (job_id, label_id)" in item for item in association_constraints)


def test_v123_backfill_is_exact_repeatable_and_preserves_jobs_and_associations(job_db) -> None:
    first_workspace = _workspace(job_db, "catalog-backfill-a")
    second_workspace = _workspace(job_db, "catalog-backfill-b")
    first = _job(job_db, first_workspace, "first")
    second = _job(job_db, first_workspace, "second")
    foreign = _job(job_db, second_workspace, "foreign")
    run = job_db.create_run(
        first_workspace,
        "run_expansion_planning",
        {"case": "catalog-backfill"},
        workspace_id=first_workspace,
    )
    internal = _job(job_db, first_workspace, "internal", str(run["id"]))
    _rewind_v123(job_db)
    labels = ("Batch", "batch", "e\u0301", "é")
    created_at = datetime(2020, 1, 2, tzinfo=UTC)
    with job_db.write() as conn:
        for job_id, label in (
            (first, "Batch"),
            (first, "batch"),
            (first, "e\u0301"),
            (first, "é"),
            (second, "Batch"),
            (foreign, "Batch"),
            (internal, "Batch"),
        ):
            conn.execute(
                "insert into job_labels(job_id, label, created_at) values (%s, %s, %s)",
                (job_id, label, created_at),
            )
        before_jobs = conn.execute(
            "select id, workspace_id, source_id, title, status, created_at, updated_at"
            " from jobs order by id"
        ).fetchall()
        before_associations = conn.execute(
            "select job_id, label, created_at from job_labels order by job_id, label"
        ).fetchall()

    init_db(TEST_DATABASE_URL)
    init_db(TEST_DATABASE_URL)

    with job_db.read() as conn:
        after_jobs = conn.execute(
            "select id, workspace_id, source_id, title, status, created_at, updated_at"
            " from jobs order by id"
        ).fetchall()
        after_associations = conn.execute(
            "select job_id, label, label_id, created_at from job_labels order by job_id, label"
        ).fetchall()
        catalog = conn.execute(
            "select id, workspace_id, name, color from job_label_catalog"
            " order by workspace_id, name"
        ).fetchall()
        null_count = conn.execute(
            "select count(*) as n from job_labels where label_id is null"
        ).fetchone()
    assert after_jobs == before_jobs
    assert [dict(row) for row in after_associations] == [
        {**dict(before), "label_id": after["label_id"]}
        for before, after in zip(before_associations, after_associations, strict=True)
    ]
    assert null_count["n"] == 0
    assert len(after_associations) == len(before_associations) == 7
    assert len(catalog) == 5
    assert {(row["workspace_id"], row["name"]) for row in catalog} == {
        (first_workspace, label) for label in labels
    } | {(second_workspace, "Batch")}
    by_name = {(row["workspace_id"], row["name"]): row for row in catalog}
    assert by_name[(first_workspace, "Batch")]["color"] == "blue"
    assert by_name[(first_workspace, "batch")]["color"] == "purple"
    assert by_name[(first_workspace, "e\u0301")]["color"] == "pink"
    assert by_name[(first_workspace, "é")]["color"] == "orange"
    assert all(row["label_id"] for row in after_associations)
    assert by_name[(first_workspace, "Batch")]["id"] != by_name[(second_workspace, "Batch")]["id"]
    assert by_name[(first_workspace, "e\u0301")]["id"] != by_name[(first_workspace, "é")]["id"]


def test_v123_constraints_reject_duplicate_names_and_colors_without_losing_rows(job_db) -> None:
    workspace_id = _workspace(job_db, "catalog-constraints")
    job_id = _job(job_db, workspace_id, "one")
    with job_db.write() as conn:
        conn.execute(
            "insert into job_label_catalog(id, workspace_id, name, color)"
            " values ('label-one', %s, 'Batch', 'blue')",
            (workspace_id,),
        )
    with pytest.raises(UniqueViolation), job_db.write() as conn:
        conn.execute(
            "insert into job_label_catalog(id, workspace_id, name, color)"
            " values ('label-two', %s, 'Batch', 'red')",
            (workspace_id,),
        )
    with pytest.raises(CheckViolation), job_db.write() as conn:
        conn.execute(
            "insert into job_label_catalog(id, workspace_id, name, color)"
            " values ('label-bad', %s, 'Other', '#1976d2')",
            (workspace_id,),
        )
    with job_db.write() as conn:
        conn.execute(
            "insert into job_labels(job_id, label, label_id) values (%s, 'Batch', 'label-one')",
            (job_id,),
        )
    with pytest.raises(UniqueViolation), job_db.write() as conn:
        conn.execute(
            "insert into job_labels(job_id, label, label_id) values (%s, 'Mirror', 'label-one')",
            (job_id,),
        )
    assert job_db.list_job_labels(workspace_id, [job_id]) == {job_id: ["Batch"]}
