from __future__ import annotations

from server.app.jobs.queries.object_reference_roots import (
    OBJECT_REFERENCE_ROOTS,
    ObjectReferenceRoots,
)
from tests.db.node_memo import memo_testlib as seed

ROOT_NAME = "node_memo_object_refs.active_storage_key"


def _roots(job_db) -> ObjectReferenceRoots:
    return ObjectReferenceRoots(
        job_db, roots=tuple(root for root in OBJECT_REFERENCE_ROOTS if root.name == ROOT_NAME)
    )


def test_only_active_entry_with_unreleased_ref_is_a_persistent_root(job_db) -> None:
    with job_db.write() as conn:
        run_id, objects = seed.seed_source(conn)
    entry = job_db.create_node_memo_entry(**seed.entry_kwargs(run_id, objects))
    key = objects[0]["storage_key"]
    roots = _roots(job_db)
    assert roots.existing([key]) == {key}

    with job_db.write() as conn:
        conn.execute(
            "update node_memo_object_refs set released_at=current_timestamp where entry_id=%s",
            (entry["id"],),
        )
    assert roots.existing([key]) == set()

    with job_db.write() as conn:
        conn.execute(
            "update node_memo_object_refs set released_at=null where entry_id=%s",
            (entry["id"],),
        )
    assert job_db.invalidate_node_memo_entry(seed.WS, entry["id"])
    assert roots.existing([key]) == set()


def test_eviction_releases_root_without_deleting_source_manifest_or_bytes(job_db) -> None:
    with job_db.write() as conn:
        run_id, objects = seed.seed_source(conn)
    entry = job_db.create_node_memo_entry(**seed.entry_kwargs(run_id, objects))
    key = objects[0]["storage_key"]

    assert job_db.evict_node_memo_entry(seed.WS, entry["id"])

    assert _roots(job_db).existing([key]) == set()
    with job_db.read() as conn:
        artifact = conn.execute(
            "select storage_key from job_artifacts where job_id=%s and name='out.json'",
            (seed.JOB_ID,),
        ).fetchone()
        ref = conn.execute(
            "select released_at from node_memo_object_refs where entry_id=%s", (entry["id"],)
        ).fetchone()
    assert artifact["storage_key"] == key
    assert ref["released_at"] is not None
