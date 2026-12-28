from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from psycopg.errors import CheckViolation, UniqueViolation

from server.app.db.migration_registry import MIGRATIONS
from server.app.db.schema import SCHEMA_VERSION
from server.app.jobs import JobQueries
from server.app.services.job_errors import NotFoundError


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


def _actor(job_db) -> dict:
    existing = job_db.get_user_credentials("admin") or job_db.get_user_credentials(
        "label-test-admin"
    )
    if existing is not None:
        return existing
    return job_db.create_user("label-test-admin", password_hash=None, role="admin")


def _add_labels(job_db, workspace_id: str, job_ids, label: str):
    return job_db.add_job_labels(workspace_id, job_ids, label, actor=_actor(job_db))


def _association_count(job_db) -> int:
    with job_db.read() as conn:
        row = conn.execute("select count(*) as n from job_labels").fetchone()
    return int(row["n"])


def test_v121_job_labels_schema_has_minimal_identity_and_indexes(job_db) -> None:
    assert SCHEMA_VERSION == 128
    assert MIGRATIONS[-1].version == 128
    assert MIGRATIONS[-1].name == "reporting_candidate_indexes"
    assert any(
        migration.version == 121 and migration.name == "job_labels" for migration in MIGRATIONS
    )
    with job_db.read() as conn:
        columns = {
            str(row["column_name"]): str(row["data_type"])
            for row in conn.execute(
                "select column_name, data_type from information_schema.columns"
                " where table_schema=current_schema() and table_name='job_labels'"
            )
        }
        primary = conn.execute(
            "select pg_get_constraintdef(oid) as definition from pg_constraint"
            " where conrelid='job_labels'::regclass and contype='p'"
        ).fetchone()
        foreign = conn.execute(
            "select confdeltype from pg_constraint"
            " where conrelid='job_labels'::regclass and contype='f'"
        ).fetchone()
        indexes = {
            str(row["indexname"]): str(row["indexdef"])
            for row in conn.execute(
                "select indexname, indexdef from pg_indexes"
                " where schemaname=current_schema() and tablename='job_labels'"
            )
        }
    assert columns == {
        "job_id": "text",
        "label": "text",
        "label_id": "text",
        "created_at": "timestamp with time zone",
    }
    assert primary is not None and primary["definition"] == "PRIMARY KEY (job_id, label)"
    assert foreign is not None and foreign["confdeltype"] == "c"
    assert "USING btree (label, job_id)" in indexes["idx_job_labels_label_job"]


@pytest.mark.parametrize("label", ["", " untrimmed ", "x" * 81, "bad\nlabel"])
def test_job_labels_reject_invalid_stored_labels(job_db, label: str) -> None:
    workspace_id = _workspace(job_db, f"label-check-{len(label)}")
    job_id = _job(job_db, workspace_id, "one")
    with pytest.raises(CheckViolation), job_db.write() as conn:
        conn.execute(
            "insert into job_labels(job_id, label) values (%s, %s)",
            (job_id, label),
        )


def test_unique_association_and_delete_cascade(job_db) -> None:
    workspace_id = _workspace(job_db, "label-cascade")
    job_id = _job(job_db, workspace_id, "one")
    first = _add_labels(job_db, workspace_id, [job_id], "Batch")
    repeat = _add_labels(job_db, workspace_id, [job_id], "Batch")
    assert (first.added_count, first.existing_count) == (1, 0)
    assert (repeat.added_count, repeat.existing_count) == (0, 1)
    with pytest.raises(UniqueViolation), job_db.write() as conn:
        conn.execute(
            "insert into job_labels(job_id, label) values (%s, 'Batch')",
            (job_id,),
        )
    job_db.delete_job(job_id)
    assert _association_count(job_db) == 0


def test_mixed_batch_dedupes_ids_and_preserves_exact_label(job_db) -> None:
    workspace_id = _workspace(job_db, "label-mixed")
    first = _job(job_db, workspace_id, "one")
    second = _job(job_db, workspace_id, "two")
    _add_labels(job_db, workspace_id, [second], "Batch")

    result = _add_labels(job_db, workspace_id, [second, first, first], "  Batch  ")
    assert result.selected_count == 2
    assert result.added_count == 1
    assert result.existing_count == 1
    assert result.inserted_job_ids == (first,)
    assert job_db.list_job_labels(workspace_id, [first, second]) == {
        first: ["Batch"],
        second: ["Batch"],
    }

    for label in ("batch", "e\u0301", "é", "Alpha"):
        _add_labels(job_db, workspace_id, [first], label)
    assert job_db.list_job_labels(workspace_id, [first])[first] == sorted(
        ["Batch", "batch", "e\u0301", "é", "Alpha"]
    )


@pytest.mark.parametrize("bad_kind", ["unknown", "foreign", "internal"])
def test_any_unusable_target_rolls_back_the_whole_batch(job_db, bad_kind: str) -> None:
    workspace_id = _workspace(job_db, f"label-atomic-{bad_kind}")
    valid_id = _job(job_db, workspace_id, "valid")
    bad_id = "unknown-job"
    if bad_kind == "foreign":
        foreign_id = _workspace(job_db, "label-atomic-foreign-ws")
        bad_id = _job(job_db, foreign_id, "foreign")
    elif bad_kind == "internal":
        run = job_db.create_run(
            workspace_id,
            "run_expansion_planning",
            {"case": "label-atomic"},
            workspace_id=workspace_id,
        )
        bad_id = _job(job_db, workspace_id, "internal", str(run["id"]))

    with pytest.raises(NotFoundError, match="^Job not found$"):
        _add_labels(job_db, workspace_id, [valid_id, bad_id], "Batch")
    assert _association_count(job_db) == 0


def test_label_write_does_not_touch_job_execution_fields(job_db) -> None:
    workspace_id = _workspace(job_db, "label-fields")
    job_id = _job(job_db, workspace_id, "one")
    before = job_db.get_job(job_id)
    _add_labels(job_db, workspace_id, [job_id], "Batch")
    after = job_db.get_job(job_id)
    assert before is not None and after is not None
    assert {key: after[key] for key in ("status", "updated_at", "execution_generation")} == {
        key: before[key] for key in ("status", "updated_at", "execution_generation")
    }


def test_concurrent_overlapping_batches_are_idempotent(job_db) -> None:
    workspace_id = _workspace(job_db, "label-concurrent")
    ids = [_job(job_db, workspace_id, str(index)) for index in range(3)]
    _actor(job_db)
    barrier = threading.Barrier(2)

    def add(selected: list[str]):
        barrier.wait(timeout=10)
        return _add_labels(job_db, workspace_id, selected, "Batch")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(add, [[ids[0], ids[1]], [ids[2], ids[1], ids[0]]]))

    assert sum(result.added_count for result in results) == 3
    assert sum(result.existing_count for result in results) == 2
    assert _association_count(job_db) == 3
    assert job_db.list_job_labels(workspace_id, ids) == {job_id: ["Batch"] for job_id in ids}


def test_delete_race_never_leaves_an_orphan_label(job_db, monkeypatch) -> None:
    workspace_id = _workspace(job_db, "label-delete-race")
    job_id = _job(job_db, workspace_id, "one")
    label_db = JobQueries(job_db.dsn_identity, job_db.jobs_dir)
    delete_db = JobQueries(job_db.dsn_identity, job_db.jobs_dir)
    actor = _actor(job_db)
    locked = threading.Event()
    allow_insert = threading.Event()
    delete_attempted = threading.Event()
    outcomes: dict[str, object] = {}

    real_label_write = label_db.write

    @contextmanager
    def pausing_write():
        with real_label_write() as conn:

            class Conn:
                def execute(self, statement, params=()):
                    cursor = conn.execute(statement, params)
                    if "for key share" in str(statement).lower():
                        locked.set()
                        if not allow_insert.wait(timeout=10):
                            raise TimeoutError("label insert was not released")
                    return cursor

            yield Conn()

    real_delete_connect = delete_db.connect

    @contextmanager
    def signalling_delete_connect():
        with real_delete_connect() as conn:

            class Conn:
                def execute(self, statement, params=()):
                    if "delete from jobs" in str(statement).lower():
                        delete_attempted.set()
                    return conn.execute(statement, params)

            yield Conn()

    monkeypatch.setattr(label_db, "write", pausing_write)
    monkeypatch.setattr(delete_db, "connect", signalling_delete_connect)

    def add() -> None:
        try:
            outcomes["added"] = label_db.add_job_labels(
                workspace_id, [job_id], "Batch", actor=actor
            ).added_count
        except Exception as exc:  # pragma: no cover - asserted below
            outcomes["add_error"] = exc

    def delete() -> None:
        try:
            delete_db.delete_job(job_id)
            outcomes["deleted"] = True
        except Exception as exc:  # pragma: no cover - asserted below
            outcomes["delete_error"] = exc

    add_thread = threading.Thread(target=add)
    delete_thread = threading.Thread(target=delete)
    add_thread.start()
    try:
        assert locked.wait(timeout=10)
        delete_thread.start()
        assert delete_attempted.wait(timeout=10)
    finally:
        allow_insert.set()
    add_thread.join(timeout=15)
    delete_thread.join(timeout=15)
    assert not add_thread.is_alive() and not delete_thread.is_alive()
    assert outcomes.get("added") == 1, outcomes
    assert outcomes.get("deleted") is True, outcomes
    assert job_db.get_job(job_id) is None
    assert _association_count(job_db) == 0
