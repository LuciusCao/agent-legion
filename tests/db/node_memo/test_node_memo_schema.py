from __future__ import annotations

import psycopg
import pytest

from tests.db.node_memo import memo_testlib as seed


def _entry(job_db):
    with job_db.write() as conn:
        run_id, objects = seed.seed_source(conn)
    return job_db.create_node_memo_entry(**seed.entry_kwargs(run_id, objects))


def test_object_ref_composite_fk_rejects_cross_workspace_attachment(job_db) -> None:
    entry = _entry(job_db)
    obj = entry["objects"][0]
    with pytest.raises(psycopg.errors.ForeignKeyViolation), job_db.write() as conn:
        conn.execute(
            "insert into node_memo_object_refs("
            " workspace_id, entry_id, name, storage_key, size_bytes, content_hash)"
            " values (%s, %s, 'foreign.json', %s, %s, %s)",
            (
                seed.OTHER_WS,
                entry["id"],
                obj["storage_key"],
                obj["size_bytes"],
                obj["content_hash"],
            ),
        )


def test_object_ref_primary_key_rejects_duplicate_output_name(job_db) -> None:
    entry = _entry(job_db)
    obj = entry["objects"][0]
    with pytest.raises(psycopg.errors.UniqueViolation), job_db.write() as conn:
        conn.execute(
            "insert into node_memo_object_refs("
            " workspace_id, entry_id, name, storage_key, size_bytes, content_hash)"
            " values (%s, %s, %s, %s, %s, %s)",
            (
                seed.WS,
                entry["id"],
                obj["name"],
                obj["storage_key"],
                obj["size_bytes"],
                obj["content_hash"],
            ),
        )


@pytest.mark.parametrize(
    "statement",
    [
        "update node_memo_entries set fingerprint_hash='invalid' where id=%s",
        "update node_memo_entries set fingerprint_version=0 where id=%s",
        "update node_memo_entries set status='evicted' where id=%s",
    ],
)
def test_entry_database_constraints_reject_invalid_identity_and_lifecycle(
    job_db, statement: str
) -> None:
    entry = _entry(job_db)
    with pytest.raises(psycopg.errors.CheckViolation), job_db.write() as conn:
        conn.execute(statement, (entry["id"],))


def test_stale_generation_and_source_run_fail_without_persistence(job_db) -> None:
    with job_db.write() as conn:
        run_id, objects = seed.seed_source(conn, generation=2)
    kwargs = seed.entry_kwargs(run_id, objects, generation=1)
    with pytest.raises(ValueError, match="generation is stale"):
        job_db.create_node_memo_entry(**kwargs)

    kwargs = seed.entry_kwargs(run_id, objects, generation=2)
    with job_db.write() as conn:
        conn.execute("update node_runs set status='failed' where id=%s", (run_id,))
    with pytest.raises(ValueError, match="not a completed source"):
        job_db.create_node_memo_entry(**kwargs)
    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from node_memo_entries").fetchone()["n"] == 0
