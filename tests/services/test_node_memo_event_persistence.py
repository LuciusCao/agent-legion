from __future__ import annotations

from typing import Any

from server.app.jobs.queries.job_node_memo_events import JobNodeMemoEventQueriesMixin
from server.app.services.node_memo_events import (
    persist_node_memo_event,
    persist_node_memo_event_tx,
)
from tests.db.node_memo import memo_testlib as seed


def _metadata() -> dict[str, Any]:
    return {
        "event": "memo_cache_defer",
        "workspace_id": seed.WS,
        "node_key": seed.NODE_KEY,
        "reason": "storage_unavailable",
        "node_execution_started": False,
        "worker_claim_count": 0,
        "sandbox_start_count": 0,
        "business_external_http_count": 0,
        "cache_write_attempted": False,
    }


def test_independent_event_write_failure_is_best_effort() -> None:
    class BrokenQueries:
        def record_node_memo_event(self, event):
            raise TimeoutError("injected event store outage")

    assert not persist_node_memo_event(
        BrokenQueries(), _metadata(), job_id=seed.JOB_ID, execution_generation=0
    )


def test_invalid_metadata_and_unlisted_events_never_touch_queries() -> None:
    class ForbiddenQueries:
        def record_node_memo_event(self, event):
            raise AssertionError("query must not be reached")

    queries = ForbiddenQueries()
    assert not persist_node_memo_event(
        queries,
        {**_metadata(), "worker_claim_count": "secret"},
        job_id=seed.JOB_ID,
        execution_generation=0,
    )
    assert not persist_node_memo_event(
        queries,
        {**_metadata(), "event": "memo_cache_hit"},
        job_id=seed.JOB_ID,
        execution_generation=0,
    )


def test_transaction_event_failure_rolls_back_only_the_event(job_db, monkeypatch) -> None:
    with job_db.write() as conn:
        seed.seed_source(conn)
        conn.execute(
            "insert into job_nodes(job_id, node_key) values (%s, %s)",
            (seed.JOB_ID, seed.NODE_KEY),
        )

    def fail_event(conn, event):
        raise RuntimeError("injected operational event failure")

    monkeypatch.setattr(
        JobNodeMemoEventQueriesMixin,
        "record_node_memo_event_tx",
        staticmethod(fail_event),
    )
    with job_db.write() as conn:
        assert not persist_node_memo_event_tx(
            conn,
            _metadata(),
            job_id=seed.JOB_ID,
            execution_generation=0,
        )
        conn.execute("update job_nodes set status='completed' where job_id=%s", (seed.JOB_ID,))

    assert job_db.get_job_node(seed.JOB_ID, seed.NODE_KEY)["status"] == "completed"
    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from node_memo_events").fetchone()["n"] == 0
