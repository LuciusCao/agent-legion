from __future__ import annotations

import psycopg
import pytest

from server.app.services.node_memo_events import persist_node_memo_event
from tests.db.node_memo import memo_testlib as seed


def _seed(job_db):
    with job_db.write() as conn:
        run_id, _ = seed.seed_source(conn)
        conn.execute(
            "insert into job_nodes(job_id, node_key, status) values (%s, %s, 'pending')",
            (seed.JOB_ID, seed.NODE_KEY),
        )
    return run_id


def _metadata(event: str = "memo_cache_defer") -> dict:
    return {
        "event": event,
        "workspace_id": seed.WS,
        "node_key": seed.NODE_KEY,
        "reason": "storage_unavailable",
        "node_execution_started": False,
        "worker_claim_count": 0,
        "sandbox_start_count": 0,
        "business_external_http_count": 0,
        "cache_write_attempted": False,
    }


def test_operational_event_aggregates_retries_and_enforces_current_ownership(job_db) -> None:
    run_id = _seed(job_db)
    metadata = _metadata()

    assert persist_node_memo_event(job_db, metadata, job_id=seed.JOB_ID, execution_generation=0)
    assert persist_node_memo_event(job_db, metadata, job_id=seed.JOB_ID, execution_generation=0)
    assert not persist_node_memo_event(job_db, metadata, job_id=seed.JOB_ID, execution_generation=1)
    assert not persist_node_memo_event(
        job_db,
        {**metadata, "workspace_id": seed.OTHER_WS},
        job_id=seed.JOB_ID,
        execution_generation=0,
    )
    assert not persist_node_memo_event(job_db, metadata, job_id="missing", execution_generation=0)

    with job_db.read() as conn:
        rows = conn.execute(
            "select occurrence_count, first_seen_at, last_seen_at, node_run_id"
            " from node_memo_events"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["occurrence_count"] == 2
    assert rows[0]["last_seen_at"] >= rows[0]["first_seen_at"]
    assert rows[0]["node_run_id"] is None

    assert persist_node_memo_event(
        job_db,
        _metadata("memo_cache_store_failed"),
        job_id=seed.JOB_ID,
        execution_generation=0,
        node_run_id=run_id,
    )
    latest = job_db.list_latest_job_node_memo_events(seed.JOB_ID)
    assert len(latest) == 1
    assert latest[0]["event"] == "memo_cache_store_failed"
    assert latest[0]["node_run_id"] == run_id


def test_latest_projection_is_per_node_and_current_generation(job_db) -> None:
    _seed(job_db)
    with job_db.write() as conn:
        conn.execute(
            "insert into job_nodes(job_id, node_key) values (%s, 'second')", (seed.JOB_ID,)
        )
    assert persist_node_memo_event(job_db, _metadata(), job_id=seed.JOB_ID, execution_generation=0)
    with job_db.write() as conn:
        conn.execute("update jobs set execution_generation=1 where id=%s", (seed.JOB_ID,))
    assert persist_node_memo_event(
        job_db,
        _metadata("memo_cache_miss"),
        job_id=seed.JOB_ID,
        execution_generation=1,
    )
    assert persist_node_memo_event(
        job_db,
        {**_metadata(), "node_key": "second"},
        job_id=seed.JOB_ID,
        execution_generation=1,
    )

    latest = job_db.list_latest_job_node_memo_events(seed.JOB_ID)
    assert {(row["node_key"], row["event"], row["execution_generation"]) for row in latest} == {
        (seed.NODE_KEY, "memo_cache_miss", 1),
        ("second", "memo_cache_defer", 1),
    }
    with job_db.write() as conn:
        conn.execute("delete from jobs where id=%s", (seed.JOB_ID,))
    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from node_memo_events").fetchone()["n"] == 0


def test_event_composite_foreign_keys_reject_cross_owner_attachments(job_db) -> None:
    run_id = _seed(job_db)
    with pytest.raises(psycopg.errors.ForeignKeyViolation), job_db.write() as conn:
        conn.execute(
            "insert into node_memo_events("
            " id, workspace_id, job_id, node_key, execution_generation, node_run_id, event)"
            " values (%s, %s, %s, %s, 0, %s, 'memo_cache_defer')",
            ("a" * 64, seed.OTHER_WS, seed.JOB_ID, seed.NODE_KEY, run_id),
        )


def test_superseded_defer_does_not_reveal_or_resolve_other_events(job_db) -> None:
    _seed(job_db)
    assert persist_node_memo_event(
        job_db,
        _metadata("memo_cache_publication_unknown"),
        job_id=seed.JOB_ID,
        execution_generation=0,
    )
    assert persist_node_memo_event(job_db, _metadata(), job_id=seed.JOB_ID, execution_generation=0)
    with job_db.write() as conn:
        current_run = conn.execute(
            "insert into node_runs(job_id, node_key, status, execution_generation)"
            " values (%s, %s, 'running', 0) returning id",
            (seed.JOB_ID, seed.NODE_KEY),
        ).fetchone()

    assert job_db.list_latest_job_node_memo_events(seed.JOB_ID) == []

    with job_db.write() as conn:
        conn.execute("delete from node_memo_events where event='memo_cache_defer'")
    unknown = job_db.list_latest_job_node_memo_events(seed.JOB_ID)
    assert [row["event"] for row in unknown] == ["memo_cache_publication_unknown"]

    assert persist_node_memo_event(
        job_db,
        {
            **_metadata("memo_cache_store_failed"),
            "node_execution_started": True,
            "cache_write_attempted": True,
        },
        job_id=seed.JOB_ID,
        execution_generation=0,
        node_run_id=current_run["id"],
    )
    store_failure = job_db.list_latest_job_node_memo_events(seed.JOB_ID)
    assert [row["event"] for row in store_failure] == ["memo_cache_store_failed"]
    assert store_failure[0]["node_run_id"] == current_run["id"]
