"""Reporting candidate identity parity and bounded PostgreSQL plans (#1695)."""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from server.app.agent_broker.reporting_candidate_sql import REPORTING_CANDIDATES_SQL
from server.app.db.migration_registry import MIGRATIONS
from server.app.db.migrations.reporting_candidate_indexes import (
    migrate_reporting_candidate_indexes,
)
from server.app.db.schema import SCHEMA_VERSION, init_db

_ORIGINAL_OR_SQL = """
with candidates as (
    select l.job_id, l.node_key, l.execution_id, l.id as lease_id,
           l.node_run_id, l.execution_generation, l.expires_at,
           r.job_id as request_job_id, r.node_key as request_node_key,
           r.execution_id as request_execution_id, r.lease_id as request_lease_id,
           r.node_run_id as request_node_run_id,
           r.execution_generation as request_generation, r.state, nr.status as run_status,
           nr.job_id as run_job_id, nr.node_key as run_node_key,
           nr.execution_generation as run_generation,
           (r.node_run_id=l.node_run_id and nr.job_id=l.job_id
            and nr.node_key=l.node_key
            and nr.execution_generation=l.execution_generation) as run_identity_matches
    from executor_leases l
    left join agent_execution_requests r
      on l.id=r.lease_id or l.execution_id=r.execution_id
      or (r.node_run_id is not null and r.node_run_id=l.node_run_id)
    left join node_runs nr on nr.id=l.node_run_id
    where l.status='active' and (l.job_id = any(%s) or r.job_id = any(%s))
    union
    select l.job_id, l.node_key, l.execution_id, l.id as lease_id,
           l.node_run_id, l.execution_generation, l.expires_at,
           r.job_id as request_job_id, r.node_key as request_node_key,
           r.execution_id as request_execution_id, r.lease_id as request_lease_id,
           r.node_run_id as request_node_run_id,
           r.execution_generation as request_generation, r.state, nr.status as run_status,
           nr.job_id as run_job_id, nr.node_key as run_node_key,
           nr.execution_generation as run_generation,
           (r.node_run_id=l.node_run_id and nr.job_id=l.job_id
            and nr.node_key=l.node_key
            and nr.execution_generation=l.execution_generation) as run_identity_matches
    from agent_execution_requests r
    left join executor_leases l
      on (l.id=r.lease_id or l.execution_id=r.execution_id
          or (r.node_run_id is not null and r.node_run_id=l.node_run_id))
      and l.status='active'
    left join node_runs nr on nr.id=coalesce(l.node_run_id, r.node_run_id)
    where r.state='reporting' and (r.job_id = any(%s) or l.job_id = any(%s))
      and (l.id is not null or nr.status='running' or not exists (
        select 1 from executor_leases finished
        join node_runs finished_run on finished_run.id=finished.node_run_id
          and finished_run.job_id=r.job_id and finished_run.node_key=r.node_key
          and finished_run.execution_generation=r.execution_generation
        where finished.id=r.lease_id and finished.status='released'
          and finished.execution_id=r.execution_id and finished.job_id=r.job_id
          and finished.node_key=r.node_key and finished.node_run_id=r.node_run_id
          and finished.execution_generation=r.execution_generation
      ))
)
select coalesce(job_id, request_job_id) as job_id,
       coalesce(node_key, request_node_key) as node_key,
       coalesce(execution_id, request_execution_id) as execution_id,
       coalesce(lease_id, '') as lease_id,
       coalesce(node_run_id, request_node_run_id, 0) as node_run_id,
       coalesce(execution_generation, request_generation, 0) as execution_generation,
       coalesce(request_job_id, '') as request_job_id,
       coalesce(request_node_key, '') as request_node_key,
       coalesce(expires_at > %s, false) as unexpired,
       coalesce(state='reporting'
        or (state is null and run_status='running'), false) as reporting_active,
       coalesce((state='reporting' or (state is null and run_status='running'))
        and (lease_id is null or not coalesce(run_identity_matches, false) or (
          (request_lease_id is null or request_lease_id<>lease_id)
          and (request_execution_id is null or request_execution_id<>execution_id)
        )), false) as reporting_unmatched,
       coalesce(state='reporting' and run_status='running'
        and request_lease_id=lease_id
        and request_execution_id=execution_id and request_job_id=job_id
        and request_node_key=node_key and run_identity_matches
        and request_generation=execution_generation, false) as reporting_owned
from candidates
order by job_id, execution_id, lease_id
"""


def _insert_requests(conn: Any, rows: list[tuple[Any, ...]]) -> None:
    conn.executemany(
        "insert into agent_execution_requests("
        "execution_id, workspace_id, job_id, node_key, agent_id, agent_definition_hash,"
        " node_concurrency_limit, state, lease_id, node_run_id, execution_generation,"
        " queued_at, manifest_json)"
        " values (%s, 'ws', %s, %s, 'agent', 'hash', 1, %s, %s, %s, %s,"
        " current_timestamp, '{}')",
        rows,
    )


def _insert_leases(conn: Any, rows: list[tuple[Any, ...]], expires_at: datetime) -> None:
    conn.executemany(
        "insert into executor_leases("
        "id, execution_id, executor_id, workspace_id, job_id, node_key, node_run_id,"
        " status, execution_generation, acquired_at, heartbeat_at, expires_at)"
        " values (%s, %s, 'worker', 'ws', %s, %s, %s, %s, %s,"
        " current_timestamp, current_timestamp, %s)",
        [(*row, expires_at) for row in rows],
    )


def _seed_identity_matrix(conn: Any, now: datetime) -> None:
    conn.execute("insert into workspaces(id, name) values ('ws', 'ws')")
    conn.executemany(
        "insert into jobs(id, workspace_id, source_type, source_id) values (%s, 'ws', 's', %s)",
        [(job_id, job_id) for job_id in ("target", "other", "outside")],
    )
    runs = [
        (1, "target", "n1", "running", 1),
        (2, "target", "n2", "completed", 1),
        (3, "target", "n3", "completed", 2),
        (4, "target", "wrong-node", "completed", 3),
        (5, "other", "n5", "running", 4),
        (6, "target", "n6", "running", 0),
        (7, "target", "n7", "completed", 0),
        (10, "target", "n10", "running", 7),
        (11, "other", "n11", "running", 6),
        (12, "outside", "n12", "running", 0),
    ]
    conn.executemany(
        "insert into node_runs(id, job_id, node_key, status, execution_generation, finished_at)"
        " values (%s, %s, %s, %s, %s,"
        " case when %s='running' then null else current_timestamp end)",
        [(*row, row[3]) for row in runs],
    )
    leases = [
        ("lease-exact", "exec-exact", "target", "n1", 1, "active", 1),
        ("lease-handoff", "exec-handoff", "target", "n3", 3, "released", 2),
        ("lease-released-drift", "exec-released-drift", "target", "n4", 4, "released", 3),
        ("lease-cross", "exec-cross", "other", "n5", 5, "active", 4),
        ("lease-only-running", "exec-only-running", "target", "n6", 6, "active", 0),
        ("lease-only-settled", "exec-only-settled", "target", "n7", 7, "active", 0),
        ("lease-outside-reporting", "exec-outside-reporting", "target", "n10", 10, "active", 7),
        ("lease-run-only", "exec-run-only-lease", "other", "n11", 11, "active", 6),
        ("lease-outside", "exec-outside", "outside", "n12", 12, "active", 0),
        ("lease-shared-a", "exec-shared-a", "other", "n5", 5, "active", 4),
        ("lease-shared-b", "exec-shared-b", "other", "n5", 5, "active", 4),
    ]
    _insert_leases(conn, leases, now + timedelta(hours=1))
    requests = [
        ("exec-exact", "target", "n1", "reporting", "lease-exact", 1, 1),
        ("exec-unmatched", "target", "n2", "reporting", "missing", 2, 1),
        ("exec-handoff", "target", "n3", "reporting", "lease-handoff", 3, 2),
        (
            "exec-released-drift",
            "target",
            "n4",
            "reporting",
            "lease-released-drift",
            4,
            3,
        ),
        ("exec-cross", "target", "n5", "done", "lease-cross", None, 4),
        (
            "exec-outside-reporting",
            "other",
            "n10",
            "reporting",
            "lease-outside-reporting",
            5,
            7,
        ),
        ("exec-run-only", "target", "n11", "reporting", "missing-run", 11, 6),
        ("exec-outside", "outside", "n12", "reporting", "lease-outside", 12, 0),
        ("exec-shared-request", "target", "n9", "reporting", "missing-shared", 5, 4),
        ("exec-settled-nonreporting", "target", "n8", "done", None, 2, 1),
        ("exec-no-run", "target", "n13", "reporting", "missing-no-run", None, 0),
    ]
    _insert_requests(conn, requests)


def _normalized(rows: list[Any]) -> list[tuple[tuple[str, Any], ...]]:
    return sorted(
        (tuple(sorted(dict(row).items())) for row in rows),
        key=repr,
    )


@pytest.mark.parametrize("job_ids", [("target",), ("other",), ("target", "other")])
def test_scoped_identity_union_matches_original_or_query(job_db, job_ids: tuple[str, ...]) -> None:
    now = datetime.now(UTC)
    with job_db.connect() as conn:
        _seed_identity_matrix(conn, now)
        expected = conn.execute(
            _ORIGINAL_OR_SQL,
            (list(job_ids), list(job_ids), list(job_ids), list(job_ids), now),
        ).fetchall()
        actual = conn.execute(
            REPORTING_CANDIDATES_SQL,
            (list(job_ids), list(job_ids), now),
        ).fetchall()

    assert _normalized(actual) == _normalized(expected)
    assert actual
    if job_ids == ("target",):
        assert len(actual) == 12


def _seed_random_identity_dataset(conn: Any, rng: random.Random, now: datetime) -> list[str]:
    job_ids = [f"j{index}" for index in range(4)]
    conn.execute("insert into workspaces(id, name) values ('ws', 'ws')")
    conn.executemany(
        "insert into jobs(id, workspace_id, source_type, source_id) values (%s, 'ws', 's', %s)",
        [(job_id, job_id) for job_id in job_ids],
    )
    runs: list[list[Any]] = []
    for run_id in range(1, 9):
        runs.append(
            [
                run_id,
                rng.choice(job_ids),
                f"run-node-{run_id}",
                rng.choice(["running", "completed", "failed", "cancelled"]),
                rng.randrange(3),
            ]
        )
    leases: list[list[Any]] = []
    for index in range(12):
        run = runs[index] if index < 5 else rng.choice(runs)
        exact = index < 5
        if exact:
            run[3] = "running" if index < 4 else "completed"
        leases.append(
            [
                f"l{index}",
                f"e{index}",
                run[1] if exact else rng.choice(job_ids),
                run[2] if exact else f"lease-node-{index}",
                run[0],
                ("active" if index < 4 else "released")
                if exact
                else rng.choice(["active", "active", "active", "released", "expired"]),
                run[4] if exact else rng.randrange(3),
            ]
        )
    conn.executemany(
        "insert into node_runs(id, job_id, node_key, status, execution_generation, finished_at)"
        " values (%s, %s, %s, %s, %s,"
        " case when %s='running' then null else current_timestamp end)",
        [(*run, run[3]) for run in runs],
    )
    _insert_leases(conn, leases, now + timedelta(hours=rng.choice([-1, 1])))

    requests: list[tuple[Any, ...]] = []
    used_execution_ids: set[str] = set()
    for index in range(16):
        linked = leases[index] if index < 5 else rng.choice(leases)
        if index < 5:
            execution_id = linked[1]
            job_id = linked[2]
            node_key = linked[3]
            state = "reporting"
            lease_id = linked[0]
            node_run_id = linked[4]
            generation = linked[6]
        else:
            execution_id = f"x{index}"
            if linked[1] not in used_execution_ids and rng.random() < 0.55:
                execution_id = linked[1]
            job_id = linked[2] if rng.random() < 0.5 else rng.choice(job_ids)
            node_key = f"request-node-{index}"
            state = rng.choice(["queued", "claimed", "reporting", "done", "cancelled"])
            lease_id = linked[0] if rng.random() < 0.6 else rng.choice([None, "", "missing"])
            node_run_id = linked[4] if rng.random() < 0.55 else rng.choice([None, *range(1, 9)])
            generation = linked[6] if rng.random() < 0.5 else rng.randrange(3)
        used_execution_ids.add(execution_id)
        requests.append((execution_id, job_id, node_key, state, lease_id, node_run_id, generation))
    _insert_requests(conn, requests)
    return job_ids


def test_randomized_identity_differential_40_datasets_200_scopes(job_db) -> None:
    now = datetime.now(UTC)
    compared_rows = 0
    with job_db.connect() as conn:
        for dataset in range(40):
            conn.execute("savepoint identity_dataset")
            job_ids = _seed_random_identity_dataset(conn, random.Random(1695 + dataset), now)
            scopes = [
                [],
                ["j0"],
                ["j1"],
                ["j0", "j2"],
                random.Random(2695 + dataset).sample(job_ids, 1 + dataset % len(job_ids)),
            ]
            for job_scope in scopes:
                expected = conn.execute(
                    _ORIGINAL_OR_SQL,
                    (job_scope, job_scope, job_scope, job_scope, now),
                ).fetchall()
                actual = conn.execute(
                    REPORTING_CANDIDATES_SQL,
                    (job_scope, job_scope, now),
                ).fetchall()
                assert _normalized(actual) == _normalized(expected), (dataset, job_scope)
                compared_rows += len(actual)
            conn.execute("rollback to savepoint identity_dataset")
            conn.execute("release savepoint identity_dataset")
    assert compared_rows > 1000


def _seed_plan_history(
    conn: Any,
    *,
    per_job_history: int = 4000,
    cross_job_history: int = 40000,
    target_active: int = 16,
    other_active: int = 64,
) -> None:
    conn.execute("insert into workspaces(id, name) values ('ws', 'ws')")
    conn.executemany(
        "insert into jobs(id, workspace_id, source_type, source_id) values (%s, 'ws', 's', %s)",
        [("target", "target"), ("other", "other")],
    )
    conn.execute(
        "insert into agent_execution_requests("
        "execution_id, workspace_id, job_id, node_key, agent_id, agent_definition_hash,"
        " node_concurrency_limit, state, execution_generation, queued_at, manifest_json)"
        " select 'target-done-' || g, 'ws', 'target', 'done-' || g, 'agent', 'hash', 1,"
        " 'done', 0, current_timestamp, '{}' from generate_series(1, %s) g",
        (per_job_history,),
    )
    _add_cross_job_history(conn, 0, cross_job_history)
    _add_active_leases(conn, 0, target_active, "target")
    _add_active_leases(conn, target_active, other_active, "other")
    _add_lease_history(conn, 20000)
    conn.execute("analyze agent_execution_requests, executor_leases, node_runs")


def _add_lease_history(conn: Any, count: int) -> None:
    conn.execute(
        "insert into node_runs(id, job_id, node_key, status, execution_generation, finished_at)"
        " select 20000 + g, 'other', 'released-' || g, 'completed', 0, current_timestamp"
        " from generate_series(1, %s::int) g",
        (count,),
    )
    conn.execute(
        "insert into executor_leases("
        "id, execution_id, executor_id, workspace_id, job_id, node_key, node_run_id,"
        " status, execution_generation, acquired_at, heartbeat_at, expires_at)"
        " select 'lease-released-' || g, 'exec-released-' || g, 'worker', 'ws', 'other',"
        " 'released-' || g, 20000 + g, 'released', 0, current_timestamp, current_timestamp,"
        " current_timestamp from generate_series(1, %s::int) g",
        (count,),
    )


def _add_cross_job_history(conn: Any, start: int, count: int) -> None:
    conn.execute(
        "insert into agent_execution_requests("
        "execution_id, workspace_id, job_id, node_key, agent_id, agent_definition_hash,"
        " node_concurrency_limit, state, execution_generation, queued_at, manifest_json)"
        " select 'other-done-' || g, 'ws', 'other', 'done-' || g, 'agent', 'hash', 1,"
        " 'done', 0, current_timestamp, '{}' from generate_series(%s::int, %s::int) g",
        (start + 1, start + count),
    )


def _add_active_leases(conn: Any, start: int, count: int, job_id: str) -> None:
    conn.execute(
        "insert into node_runs(id, job_id, node_key, status, execution_generation)"
        " select 10000 + g, %s, 'active-' || g, 'running', 0"
        " from generate_series(%s::int, %s::int) g",
        (job_id, start + 1, start + count),
    )
    conn.execute(
        "insert into executor_leases("
        "id, execution_id, executor_id, workspace_id, job_id, node_key, node_run_id,"
        " status, execution_generation, acquired_at, heartbeat_at, expires_at)"
        " select 'lease-active-' || g, 'exec-active-' || g, 'worker', 'ws', %s,"
        " 'active-' || g, 10000 + g, 'active', 0, current_timestamp, current_timestamp,"
        " timestamptz '2999-01-01' from generate_series(%s::int, %s::int) g",
        (job_id, start + 1, start + count),
    )
    conn.execute(
        "insert into agent_execution_requests("
        "execution_id, workspace_id, job_id, node_key, agent_id, agent_definition_hash,"
        " node_concurrency_limit, state, lease_id, node_run_id, execution_generation,"
        " queued_at, manifest_json)"
        " select 'exec-active-' || g, 'ws', %s, 'active-' || g, 'agent', 'hash', 1,"
        " 'reporting', 'lease-active-' || g, 10000 + g, 0, current_timestamp, '{}'"
        " from generate_series(%s::int, %s::int) g",
        (job_id, start + 1, start + count),
    )


def _walk(plan: Any):
    if isinstance(plan, list):
        for item in plan:
            yield from _walk(item)
    elif isinstance(plan, dict):
        if "Plan" in plan:
            yield from _walk(plan["Plan"])
        else:
            yield plan
            for key in ("Plans", "InitPlan", "SubPlan"):
                yield from _walk(plan.get(key))


def _explain(conn: Any, job_id: str = "target") -> Any:
    row = conn.execute(
        "explain (analyze, format json) " + REPORTING_CANDIDATES_SQL,
        ([job_id], [job_id], datetime.now(UTC)),
    ).fetchone()
    document = row["QUERY PLAN"]
    return json.loads(document) if isinstance(document, str) else document


def _base_relation_work(plan: Any) -> list[tuple[Any, ...]]:
    return sorted(
        (
            str(node.get("Relation Name")),
            str(node.get("Index Name")),
            int(node.get("Actual Rows", 0)),
            int(node.get("Actual Loops", 0)),
        )
        for node in _walk(plan)
        if node.get("Relation Name") in {"agent_execution_requests", "executor_leases", "node_runs"}
    )


def test_candidate_plan_stays_indexed_when_global_history_and_active_leases_grow(job_db) -> None:
    with job_db.connect() as conn:
        _seed_plan_history(conn)
        first = _explain(conn)
        _add_cross_job_history(conn, 40000, 40000)
        _add_active_leases(conn, 80, 64, "other")
        conn.execute("analyze agent_execution_requests, executor_leases, node_runs")
        second = _explain(conn)
        _add_active_leases(conn, 144, 1024, "other")
        conn.execute("analyze agent_execution_requests, executor_leases, node_runs")
        third = _explain(conn)
        _add_active_leases(conn, 1168, 7040, "other")
        conn.execute("analyze agent_execution_requests, executor_leases, node_runs")
        fourth = _explain(conn)

        for plan in (first, second, third, fourth):
            work = _base_relation_work(plan)
            actual_work = sum(rows * loops for _relation, _index, rows, loops in work)
            assert 0 < actual_work <= 3 * 4016, work
            nodes = list(_walk(plan))
            sequential = [
                (node.get("Relation Name"), node.get("Actual Rows"), node.get("Actual Loops"))
                for node in nodes
                if node.get("Node Type") == "Seq Scan"
                and node.get("Relation Name")
                in {"agent_execution_requests", "executor_leases", "node_runs"}
            ]
            assert not sequential, sequential
            rendered = str(plan)
            assert "idx_agent_requests_job" in rendered
            assert "idx_agent_requests_lease" in rendered
            assert "idx_executor_leases_active_node_run" in rendered
            assert plan[0]["Plan"]["Actual Rows"] == 16


@pytest.mark.fresh_schema
def test_reporting_candidate_index_migration_is_idempotent(job_db) -> None:
    with job_db.connect() as conn:
        migrate_reporting_candidate_indexes(conn)
        migrate_reporting_candidate_indexes(conn)
        rows = conn.execute(
            "select indexname from pg_indexes where schemaname=current_schema()"
            " and indexname = any(%s)",
            (
                [
                    "idx_agent_requests_job",
                    "idx_agent_requests_lease",
                    "idx_executor_leases_active_node_run",
                ],
            ),
        ).fetchall()
    assert {row["indexname"] for row in rows} == {
        "idx_agent_requests_job",
        "idx_agent_requests_lease",
        "idx_executor_leases_active_node_run",
    }


@pytest.mark.fresh_schema
def test_reporting_candidate_index_upgrade_from_v127(job_db) -> None:
    assert SCHEMA_VERSION == 129
    assert [(migration.version, migration.name) for migration in MIGRATIONS[-3:]] == [
        (127, "package_physical_lifecycle"),
        (128, "reporting_candidate_indexes"),
        (129, "node_memo_events"),
    ]
    indexes = {
        "idx_agent_requests_job",
        "idx_agent_requests_lease",
        "idx_executor_leases_active_node_run",
    }
    with job_db.connect() as conn:
        conn.execute("drop table if exists node_memo_events")
        conn.execute("drop index if exists idx_jobs_id_workspace")
        conn.execute("drop index if exists idx_node_runs_id_job_node_generation")
        for index in sorted(indexes):
            conn.execute(f"drop index if exists {index}")
        conn.execute("delete from schema_migrations where version >= 128")

    init_db(job_db.dsn_identity)
    init_db(job_db.dsn_identity)

    with job_db.connect() as conn:
        rows = conn.execute(
            "select indexname from pg_indexes where schemaname=current_schema()"
            " and indexname = any(%s)",
            (list(indexes),),
        ).fetchall()
        applied = conn.execute(
            "select version, name from schema_migrations where version >= 127 order by version"
        ).fetchall()
    assert {row["indexname"] for row in rows} == indexes
    assert [(row["version"], row["name"]) for row in applied] == [
        (127, "package_physical_lifecycle"),
        (128, "reporting_candidate_indexes"),
        (129, "node_memo_events"),
    ]
