from __future__ import annotations

import threading

from server.app.db.connection import connect_database
from tests.db.node_memo import memo_testlib as seed
from tests.helpers.pg_waits import backend_pid, wait_until_blocked_by


def test_create_rechecks_source_artifact_after_waiting_for_supersede(job_db) -> None:
    with job_db.write() as conn:
        run_id, objects = seed.seed_source(conn)
    kwargs = seed.entry_kwargs(run_id, objects)
    holder = connect_database(job_db.dsn_identity)
    errors: list[Exception] = []

    def create() -> None:
        try:
            job_db.create_node_memo_entry(**kwargs)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=create)
    try:
        with holder:
            holder.execute(
                "select storage_key from job_artifacts where job_id=%s and name='out.json'"
                " for update",
                (seed.JOB_ID,),
            )
            thread.start()
            try:
                wait_until_blocked_by(backend_pid(holder), thread=thread)
            finally:
                holder.execute(
                    "update job_artifacts set storage_key=%s where job_id=%s and name='out.json'",
                    (
                        objects[0]["storage_key"].replace("/out.json", "/replacement.json"),
                        seed.JOB_ID,
                    ),
                )
        thread.join(timeout=15)
    finally:
        if thread.is_alive():
            thread.join(timeout=15)
        holder.close()

    assert not thread.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], ValueError)
    assert "source artifact identity is stale" in str(errors[0])
    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from node_memo_entries").fetchone()["n"] == 0


def test_create_rechecks_source_job_after_waiting_for_delete(job_db) -> None:
    with job_db.write() as conn:
        run_id, objects = seed.seed_source(conn)
    kwargs = seed.entry_kwargs(run_id, objects)
    holder = connect_database(job_db.dsn_identity)
    errors: list[Exception] = []

    def create() -> None:
        try:
            job_db.create_node_memo_entry(**kwargs)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=create)
    try:
        with holder:
            holder.execute("select id from jobs where id=%s for update", (seed.JOB_ID,))
            thread.start()
            try:
                wait_until_blocked_by(backend_pid(holder), thread=thread)
            finally:
                holder.execute("delete from jobs where id=%s", (seed.JOB_ID,))
        thread.join(timeout=15)
    finally:
        if thread.is_alive():
            thread.join(timeout=15)
        holder.close()

    assert not thread.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], ValueError)
    assert "source job or execution generation is stale" in str(errors[0])
    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from node_memo_entries").fetchone()["n"] == 0
