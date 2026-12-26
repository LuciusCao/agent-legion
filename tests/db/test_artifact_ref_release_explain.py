"""Rolled-back plans for recent-job keyset CAS ref candidate scans (#1695 R1)."""

from __future__ import annotations

from typing import Any

import pytest

from server.app.jobs.queries.artifact_ref_release_scan import _SCAN_SQL


class _Rollback(Exception):
    pass


def _walk(plan: Any):
    if isinstance(plan, list):
        for item in plan:
            yield from _walk(item)
    elif isinstance(plan, dict):
        yield plan
        for key in ("Plans", "InitPlan", "SubPlan"):
            yield from _walk(plan.get(key))


def _seed_scan_history(conn: Any) -> None:
    conn.execute("insert into workspaces(id, name) values ('explain-ws', 'explain')")
    ids = (
        "select 'hist-' || g as id from generate_series(1, 5000) g"
        " union all select 'recent-' || g from generate_series(1, 8) g"
    )
    conn.execute(
        "insert into jobs(id, workspace_id, source_type, source_id, title, status, storage_dir, updated_at)"
        " select id, 'explain-ws', 's', 's', 't', 'completed', 'jobs/explain/' || id,"
        " case when id like 'hist-%' then now()-make_interval(days => 2)"
        " else now()-make_interval(hours => 1) end from (" + ids + ") source"
    )
    conn.execute(
        "insert into artifacts(hash, size)"
        " select encode(sha256(convert_to(id, 'UTF8')), 'hex'), 1 from (" + ids + ") source"
    )
    conn.execute(
        "insert into artifact_refs(job_id, node_key, name, hash)"
        " select id, 'consumer', 'nested/input.bin', encode(sha256(convert_to(id, 'UTF8')), 'hex')"
        " from (" + ids + ") source"
    )
    conn.execute(
        "insert into job_artifacts(job_id, node_key, name, storage_key, size_bytes, content_hash)"
        " select id, 'producer', 'nested/input.bin', 'jobs/explain-ws/' || id || '/input.bin', 1,"
        " encode(sha256(convert_to(id, 'UTF8')), 'hex') from (" + ids + ") source"
    )
    conn.execute("analyze")


def _scan_params(limit: int) -> tuple[Any, ...]:
    epoch = "1970-01-01T00:00:00+00:00"
    return (
        1,
        0,
        False,
        "",
        "",
        "",
        False,
        epoch,
        epoch,
        "",
        limit,
        False,
        "",
        "",
        "",
        limit,
    )


def test_candidate_plan_is_index_driven_and_scales_with_batch_not_history(job_db) -> None:
    plans: dict[int, Any] = {}
    with pytest.raises(_Rollback), job_db.write() as conn:
        _seed_scan_history(conn)
        for limit in (1, 4):
            row = conn.execute(
                "explain (analyze, format json) " + _SCAN_SQL, _scan_params(limit)
            ).fetchone()
            plans[limit] = row["QUERY PLAN"]
        raise _Rollback

    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from jobs").fetchone()["n"] == 0
    assert plans.keys() == {1, 4}
    for limit, plan in plans.items():
        nodes = list(_walk(plan))
        assert not [node for node in nodes if node.get("Node Type") == "Seq Scan"]
        actual_rows = [int(node.get("Actual Rows", 0)) for node in nodes]
        assert max(actual_rows) <= limit, (limit, max(actual_rows), plan)
        rendered = str(plan)
        assert "idx_jobs_completed_updated_at_id" in rendered
        assert "idx_job_artifacts_job_name_uploaded" in rendered
        assert "CTE recent_jobs" in rendered
        assert "CTE scanned_refs" in rendered
