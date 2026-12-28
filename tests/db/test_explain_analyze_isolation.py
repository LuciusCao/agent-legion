from __future__ import annotations

import threading
import uuid

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from tests.helpers.pg_waits import backend_pid, wait_until_waiter_blocked_by
from tests.postgres_support import BASE_DATABASE_URL


def _admin_dsn() -> str:
    params = conninfo_to_dict(BASE_DATABASE_URL)
    params.pop("dbname", None)
    return make_conninfo(**params, dbname="postgres")


def _database_dsn(dbname: str) -> str:
    params = conninfo_to_dict(BASE_DATABASE_URL)
    params.pop("dbname", None)
    return make_conninfo(**params, dbname=dbname)


def test_scoped_analyze_does_not_wait_for_another_schema(job_db) -> None:
    dbname = f"agent_legion_analyze_{uuid.uuid4().hex}"
    dsn = _database_dsn(dbname)
    try:
        with psycopg.connect(_admin_dsn(), autocommit=True) as admin:
            admin.execute(sql.SQL("create database {}").format(sql.Identifier(dbname)))
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("create schema explain_current")
            conn.execute("create schema explain_other")
            conn.execute("create table explain_current.jobs(id integer)")
            conn.execute("create table explain_current.artifact_refs(id integer)")
            conn.execute("create table explain_other.blocked(id integer)")

        with psycopg.connect(dsn, autocommit=True) as analyzer:
            analyzer.execute("set search_path to explain_current")
            analyzer.execute("set lock_timeout = '200ms'")
            analyzer.execute("set statement_timeout = '5s'")
            with psycopg.connect(dsn) as holder:
                holder.execute("lock table explain_other.blocked in access exclusive mode")
                analyzer.execute("analyze jobs, artifact_refs")

                waiter_pids = []
                waiter_ready = threading.Event()
                errors = []

                def run_bare_analyze() -> None:
                    with psycopg.connect(dsn, autocommit=True) as bare:
                        bare.execute("set search_path to explain_current")
                        bare.execute("set lock_timeout = '200ms'")
                        bare.execute("set statement_timeout = '5s'")
                        waiter_pids.append(backend_pid(bare))
                        waiter_ready.set()
                        try:
                            bare.execute("analyze")
                        except Exception as exc:
                            errors.append(exc)

                waiter = threading.Thread(target=run_bare_analyze)
                waiter.start()
                assert waiter_ready.wait(timeout=15)
                try:
                    wait_until_waiter_blocked_by(
                        waiter_pids[0],
                        backend_pid(holder),
                        thread=waiter,
                        dsn=dsn,
                    )
                    waiter.join(timeout=15)
                finally:
                    holder.rollback()
                    waiter.join(timeout=15)
                assert not waiter.is_alive()
                assert len(errors) == 1
                assert isinstance(errors[0], psycopg.errors.LockNotAvailable)
                holder.execute("lock table explain_other.blocked in access exclusive mode")
                analyzer.execute("analyze jobs, artifact_refs")
                holder.rollback()
    finally:
        with psycopg.connect(_admin_dsn(), autocommit=True) as admin:
            admin.execute(
                sql.SQL("drop database if exists {} with (force)").format(sql.Identifier(dbname))
            )
