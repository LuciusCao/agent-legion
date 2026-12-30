from __future__ import annotations

import pytest

from server.app.db.migration_registry import MIGRATIONS
from server.app.db.schema import SCHEMA_VERSION, init_db

pytestmark = pytest.mark.fresh_schema

_REPORTING_INDEXES = (
    "idx_agent_requests_job",
    "idx_agent_requests_lease",
    "idx_executor_leases_active_node_run",
)
_EVENT_INDEXES = (
    "idx_jobs_id_workspace",
    "idx_node_runs_id_job_node_generation",
    "idx_node_memo_events_job_generation",
)


def _index_oids(conn, indexes: tuple[str, ...]) -> dict[str, str]:
    rows = conn.execute(
        "select c.relname as indexname, c.oid::text as oid"
        " from pg_class c join pg_namespace n on n.oid=c.relnamespace"
        " where n.nspname=current_schema() and c.relname = any(%s)",
        (list(indexes),),
    ).fetchall()
    return {str(row["indexname"]): str(row["oid"]) for row in rows}


def test_v129_operational_event_upgrade_preserves_v128_index_identities(job_db) -> None:
    assert SCHEMA_VERSION == 129
    assert [(migration.version, migration.name) for migration in MIGRATIONS[-2:]] == [
        (128, "reporting_candidate_indexes"),
        (129, "node_memo_events"),
    ]
    with job_db.read() as conn:
        assert (
            conn.execute("select to_regclass('node_memo_events') as table").fetchone()["table"]
            is not None
        )
        reporting_oids = _index_oids(conn, _REPORTING_INDEXES)
        assert set(reporting_oids) == set(_REPORTING_INDEXES)

    with job_db.write() as conn:
        conn.execute("drop table if exists node_memo_events")
        conn.execute("drop index if exists idx_jobs_id_workspace")
        conn.execute("drop index if exists idx_node_runs_id_job_node_generation")
        conn.execute("delete from schema_migrations where version=129")
        assert _index_oids(conn, _REPORTING_INDEXES) == reporting_oids

    init_db(job_db.dsn_identity)
    init_db(job_db.dsn_identity)

    with job_db.read() as conn:
        assert (
            conn.execute("select to_regclass('node_memo_events') as table").fetchone()["table"]
            is not None
        )
        assert _index_oids(conn, _REPORTING_INDEXES) == reporting_oids
        assert set(_index_oids(conn, _EVENT_INDEXES)) == set(_EVENT_INDEXES)
        applied = conn.execute(
            "select version, name from schema_migrations where version >= 128 order by version"
        ).fetchall()
    assert [(row["version"], row["name"]) for row in applied] == [
        (128, "reporting_candidate_indexes"),
        (129, "node_memo_events"),
    ]
