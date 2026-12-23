from __future__ import annotations

import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from psycopg.errors import CheckViolation

from server.app.jobs import JobQueries
from server.app.services.job_errors import (
    ConflictError,
    ForbiddenError,
    InvalidOperationError,
    NotFoundError,
)
from tests.postgres_support import TEST_DATABASE_URL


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


def _actor(job_db, workspace_id: str, role: str = "editor") -> dict:
    user = job_db.create_user(f"user-{workspace_id}-{role}", password_hash=None)
    if role != "nonmember":
        job_db.upsert_workspace_member(workspace_id, user["id"], role)
    return user


def _admin(job_db) -> dict:
    return job_db.create_user("catalog-admin", password_hash=None, role="admin")


def _catalog_count(job_db) -> int:
    with job_db.read() as conn:
        return int(conn.execute("select count(*) as n from job_label_catalog").fetchone()["n"])


def _association_count(job_db) -> int:
    with job_db.read() as conn:
        return int(conn.execute("select count(*) as n from job_labels").fetchone()["n"])


@pytest.mark.fresh_schema
def test_catalog_db_preserves_legacy_whitespace_while_authoring_trims(job_db) -> None:
    workspace_id = _workspace(job_db, "catalog-unicode-whitespace")
    actor = _actor(job_db, workspace_id)
    whitespace = tuple(chr(cp) for cp in range(0x110000) if chr(cp).isspace())
    assert len(whitespace) == 29
    legacy_whitespace = tuple(
        character
        for character in whitespace
        if character != " " and unicodedata.category(character) != "Cc"
    )
    assert len(legacy_whitespace) == 18
    for character in legacy_whitespace:
        codepoint = ord(character)
        name = f"{character}Legacy{character}"
        with job_db.write() as conn:
            conn.execute(
                "insert into job_label_catalog(id, workspace_id, name, color)"
                " values (%s, %s, %s, 'blue')",
                (f"space-{codepoint:04x}", workspace_id, name),
            )
            stored = conn.execute(
                "select name from job_label_catalog where id=%s",
                (f"space-{codepoint:04x}",),
            ).fetchone()
        assert stored is not None and stored["name"] == name
        with job_db.write() as conn:
            conn.execute("delete from job_label_catalog where id=%s", (f"space-{codepoint:04x}",))

    for character in whitespace:
        codepoint = ord(character)
        if unicodedata.category(character) == "Cc":
            with pytest.raises(CheckViolation), job_db.write() as conn:
                conn.execute(
                    "insert into job_label_catalog(id, workspace_id, name, color)"
                    " values (%s, %s, %s, 'blue')",
                    (f"control-{codepoint:04x}", workspace_id, f"A{character}B"),
                )
            with pytest.raises(InvalidOperationError):
                job_db.create_workspace_job_label(workspace_id, f"A{character}B", "blue", actor)
            continue
        created = job_db.create_workspace_job_label(
            workspace_id, f"{character}Batch{character}", "blue", actor
        )
        assert created.label is not None and created.label["name"] == "Batch"
        job_db.delete_workspace_job_label(workspace_id, created.label["id"], actor)


def test_catalog_length_uses_codepoints_for_non_bmp_names(job_db) -> None:
    workspace_id = _workspace(job_db, "catalog-non-bmp-length")
    actor = _actor(job_db, workspace_id)
    created = job_db.create_workspace_job_label(workspace_id, "😀" * 80, "blue", actor)
    assert created.label is not None and len(created.label["name"]) == 80
    with pytest.raises(CheckViolation), job_db.write() as conn:
        conn.execute(
            "insert into job_label_catalog(id, workspace_id, name, color)"
            " values ('too-long', %s, %s, 'blue')",
            (workspace_id, "😀" * 81),
        )


def test_create_add_rename_recolor_and_delete_keep_one_stable_identity(job_db) -> None:
    workspace_id = _workspace(job_db, "catalog-lifecycle")
    first = _job(job_db, workspace_id, "first")
    second = _job(job_db, workspace_id, "second")
    run = job_db.create_run(
        workspace_id,
        "run_expansion_planning",
        {"case": "catalog-lifecycle"},
        workspace_id=workspace_id,
    )
    internal = _job(job_db, workspace_id, "internal", str(run["id"]))
    actor = _actor(job_db, workspace_id)
    created = job_db.create_workspace_job_label(workspace_id, "  Batch  ", None, actor)
    assert created.catalog_changed is True
    assert created.label is not None
    label_id = created.label["id"]
    assert created.label["color"] == "blue"
    assert created.label["job_count"] == 0
    with job_db.write() as conn:
        conn.execute(
            "insert into job_labels(job_id, label, label_id) values (%s, 'Batch', %s)",
            (internal, label_id),
        )
    with pytest.raises(ConflictError):
        job_db.create_workspace_job_label(workspace_id, " Batch ", "red", actor)
    other = job_db.create_workspace_job_label(workspace_id, "batch", "red", actor)
    assert other.label is not None and other.label["id"] != label_id
    nfc = job_db.create_workspace_job_label(workspace_id, "é", "teal", actor)
    nfd = job_db.create_workspace_job_label(workspace_id, "e\u0301", "pink", actor)
    assert nfc.label is not None and nfd.label is not None
    assert nfc.label["id"] != nfd.label["id"]

    added = job_db.add_job_labels_authorized(
        workspace_id,
        [second, first, first],
        label_id=label_id,
        actor=actor,
    )
    assert added.inserted_job_ids == tuple(sorted((first, second)))
    assert added.label_id == label_id
    before = job_db.get_job(first)
    renamed = job_db.update_workspace_job_label(workspace_id, label_id, "Renamed", "purple", actor)
    assert renamed.affected_job_ids == tuple(sorted((first, second)))
    assert renamed.label is not None and renamed.label["job_count"] == 2
    assert job_db.list_job_labels(workspace_id, [first, second]) == {
        first: ["Renamed"],
        second: ["Renamed"],
    }
    with job_db.read() as conn:
        internal_mirror = conn.execute(
            "select label from job_labels where job_id=%s", (internal,)
        ).fetchone()
    assert internal_mirror is not None and internal_mirror["label"] == "Renamed"

    recolored = job_db.update_workspace_job_label(workspace_id, label_id, None, "orange", actor)
    assert recolored.affected_job_ids == tuple(sorted((first, second)))
    assert recolored.label is not None and recolored.label["color"] == "orange"
    assert recolored.label["name"] == "Renamed"
    no_op = job_db.update_workspace_job_label(workspace_id, label_id, "Renamed", "orange", actor)
    assert no_op.changed is False and no_op.affected_job_ids == ()
    after = job_db.get_job(first)
    assert before is not None and after is not None
    assert before["updated_at"] == after["updated_at"]

    with pytest.raises(ConflictError):
        job_db.update_workspace_job_label(workspace_id, other.label["id"], "Renamed", None, actor)
    job_db.add_job_labels_authorized(workspace_id, [first], label_id=other.label["id"], actor=actor)
    removed = job_db.remove_workspace_job_label(workspace_id, first, label_id, actor)
    assert removed.association_changed is True
    assert job_db.get_job(first) is not None
    assert job_db.list_job_labels(workspace_id, [first, second]) == {
        first: ["batch"],
        second: ["Renamed"],
    }
    assert removed.label is not None and removed.label["job_count"] == 1
    remaining = job_db.list_workspace_job_labels(workspace_id)["labels"]
    assert next(item for item in remaining if item["id"] == label_id)["job_count"] == 1
    deleted = job_db.delete_workspace_job_label(workspace_id, label_id, actor)
    assert deleted.affected_job_ids == (second,)
    assert deleted.removed_job_count == 1
    assert job_db.get_job(second) is not None
    assert job_db.get_job(internal) is not None
    assert job_db.list_job_labels(workspace_id, [second]) == {second: []}
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from job_labels where job_id=%s", (internal,)
            ).fetchone()["n"]
            == 0
        )
    with pytest.raises(NotFoundError):
        job_db.remove_workspace_job_label(workspace_id, second, label_id, actor)


def test_full_catalog_lifecycle_needs_only_one_pool_connection(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AGENT_LEGION_DB_POOL_MAX_SIZE", "1")
    separator = "&" if "?" in TEST_DATABASE_URL else "?"
    dsn = f"{TEST_DATABASE_URL}{separator}application_name=job_label_catalog_pool1"
    db = JobQueries(dsn, tmp_path / "jobs")
    workspace_id = _workspace(db, "catalog-pool-one")
    job_id = _job(db, workspace_id, "one")
    actor = _actor(db, workspace_id)
    created = db.create_workspace_job_label(workspace_id, "Batch", "blue", actor)
    assert created.label is not None
    label_id = created.label["id"]
    added = db.add_job_labels_authorized(workspace_id, [job_id], label_id=label_id, actor=actor)
    assert added.added_count == 1
    renamed = db.update_workspace_job_label(workspace_id, label_id, "Renamed", "red", actor)
    assert renamed.affected_job_ids == (job_id,)
    removed = db.remove_workspace_job_label(workspace_id, job_id, label_id, actor)
    assert removed.association_changed is True
    deleted = db.delete_workspace_job_label(workspace_id, label_id, actor)
    assert deleted.catalog_changed is True
    assert db.get_job(job_id) is not None


def test_new_name_color_conflict_and_any_bad_job_roll_back_every_write(job_db) -> None:
    workspace_id = _workspace(job_db, "catalog-rollback")
    first = _job(job_db, workspace_id, "first")
    second = _job(job_db, workspace_id, "second")
    actor = _actor(job_db, workspace_id)
    created = job_db.create_workspace_job_label(workspace_id, "Batch", "red", actor)
    assert created.label is not None
    with pytest.raises(ConflictError):
        job_db.add_job_labels_authorized(
            workspace_id,
            [first],
            label="Batch",
            color="blue",
            actor=actor,
        )
    assert job_db.list_job_labels(workspace_id, [first]) == {first: []}
    with pytest.raises(NotFoundError):
        job_db.add_job_labels_authorized(
            workspace_id,
            [first, second, "missing"],
            label="New",
            color="green",
            actor=actor,
        )
    assert _association_count(job_db) == 0
    assert _catalog_count(job_db) == 1
    unchanged = job_db.list_workspace_job_labels(workspace_id)["labels"][0]
    assert unchanged["color"] == "red"


def test_legacy_null_is_read_with_fallback_and_backfilled_only_when_touched(job_db) -> None:
    workspace_id = _workspace(job_db, "catalog-legacy-null")
    first = _job(job_db, workspace_id, "first")
    second = _job(job_db, workspace_id, "second")
    actor = _actor(job_db, workspace_id)
    with job_db.write() as conn:
        conn.execute("insert into job_labels(job_id, label) values (%s, 'Legacy')", (first,))
        conn.execute("insert into job_labels(job_id, label) values (%s, 'Legacy')", (second,))
    labels, details = job_db.list_job_label_projection(workspace_id, [first, second])
    assert labels == {first: ["Legacy"], second: ["Legacy"]}
    assert details[first][0]["id"] == ""
    assert details[first][0]["color"] == details[second][0]["color"]

    result = job_db.add_job_labels_authorized(workspace_id, [first], label="Legacy", actor=actor)
    assert result.added_count == 0
    assert result.existing_count == 1
    assert result.changed_job_ids == (first,)
    labels, details = job_db.list_job_label_projection(workspace_id, [first, second])
    assert details[first][0]["id"] == result.label_id
    assert details[second][0]["id"] == ""
    with job_db.read() as conn:
        nulls = conn.execute(
            "select job_id from job_labels where label_id is null order by job_id"
        ).fetchall()
    assert [row["job_id"] for row in nulls] == [second]


def test_cross_workspace_references_and_internal_jobs_fail_closed(job_db) -> None:
    workspace_id = _workspace(job_db, "catalog-scope")
    foreign_workspace = _workspace(job_db, "catalog-scope-foreign")
    job_id = _job(job_db, workspace_id, "one")
    foreign_job = _job(job_db, foreign_workspace, "foreign")
    actor = _actor(job_db, workspace_id)
    foreign_actor = _actor(job_db, foreign_workspace)
    foreign_label = job_db.create_workspace_job_label(
        foreign_workspace, "Foreign", "blue", foreign_actor
    )
    assert foreign_label.label is not None
    foreign_id = foreign_label.label["id"]
    with pytest.raises(NotFoundError):
        job_db.add_job_labels_authorized(workspace_id, [job_id], label_id=foreign_id, actor=actor)
    with pytest.raises(NotFoundError):
        job_db.add_job_labels_authorized(
            workspace_id, [job_id, foreign_job], label="Local", actor=actor
        )
    run = job_db.create_run(
        workspace_id,
        "run_expansion_planning",
        {"case": "catalog-scope"},
        workspace_id=workspace_id,
    )
    internal = _job(job_db, workspace_id, "internal", str(run["id"]))
    with pytest.raises(NotFoundError):
        job_db.add_job_labels_authorized(
            workspace_id, [job_id, internal], label="Local", actor=actor
        )
    assert job_db.list_job_labels(workspace_id, [job_id]) == {job_id: []}


def test_concurrent_rename_to_one_name_has_one_winner_and_consistent_mirrors(job_db) -> None:
    workspace_id = _workspace(job_db, "catalog-concurrent-rename")
    actor = _actor(job_db, workspace_id)
    first_job = _job(job_db, workspace_id, "first")
    second_job = _job(job_db, workspace_id, "second")
    first = job_db.create_workspace_job_label(workspace_id, "First", "blue", actor).label
    second = job_db.create_workspace_job_label(workspace_id, "Second", "red", actor).label
    assert first is not None and second is not None
    job_db.add_job_labels_authorized(workspace_id, [first_job], label_id=first["id"], actor=actor)
    job_db.add_job_labels_authorized(workspace_id, [second_job], label_id=second["id"], actor=actor)
    dbs = [JobQueries(job_db.dsn_identity, job_db.jobs_dir) for _ in range(2)]
    barrier = threading.Barrier(2)

    def rename(args):
        db, label_id = args
        barrier.wait(timeout=10)
        try:
            return db.update_workspace_job_label(workspace_id, label_id, "Target", None, actor)
        except Exception as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(rename, zip(dbs, [first["id"], second["id"]], strict=True)))
    winners = [result for result in results if not isinstance(result, Exception)]
    assert len(winners) == 1
    assert sum(isinstance(result, ConflictError) for result in results) == 1
    with job_db.read() as conn:
        catalog = conn.execute("select id, name from job_label_catalog order by id").fetchall()
        mirrors = conn.execute(
            "select jl.label_id, jl.label, c.name from job_labels jl"
            " join job_label_catalog c on c.id=jl.label_id order by jl.job_id"
        ).fetchall()
    assert sum(row["name"] == "Target" for row in catalog) == 1
    assert len(catalog) == 2
    assert all(row["label"] == row["name"] for row in mirrors)
    assert winners[0].label is not None
    assert {row["label_id"] for row in mirrors} == {first["id"], second["id"]}


def test_delete_add_race_has_one_linearizable_outcome_and_preserves_job(job_db) -> None:
    workspace_id = _workspace(job_db, "catalog-delete-add-race")
    actor = _actor(job_db, workspace_id)
    job_id = _job(job_db, workspace_id, "one")
    label = job_db.create_workspace_job_label(workspace_id, "Batch", "blue", actor).label
    assert label is not None
    delete_db = JobQueries(job_db.dsn_identity, job_db.jobs_dir)
    add_db = JobQueries(job_db.dsn_identity, job_db.jobs_dir)
    barrier = threading.Barrier(2)

    def delete():
        barrier.wait(timeout=10)
        return delete_db.delete_workspace_job_label(workspace_id, label["id"], actor)

    def add():
        barrier.wait(timeout=10)
        try:
            return add_db.add_job_labels_authorized(
                workspace_id, [job_id], label_id=label["id"], actor=actor
            )
        except Exception as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        deleted = pool.submit(delete)
        added = pool.submit(add)
        delete_result = deleted.result(timeout=15)
        add_result = added.result(timeout=15)
    assert delete_result.catalog_changed is True
    assert not isinstance(add_result, Exception) or isinstance(add_result, NotFoundError)
    assert job_db.get_job(job_id) is not None
    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from job_label_catalog").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from job_labels").fetchone()["n"] == 0


def test_mirror_failure_rolls_back_catalog_rename_and_every_mirror(job_db, monkeypatch) -> None:
    workspace_id = _workspace(job_db, "catalog-rename-rollback")
    actor = _actor(job_db, workspace_id)
    first = _job(job_db, workspace_id, "first")
    second = _job(job_db, workspace_id, "second")
    label = job_db.create_workspace_job_label(workspace_id, "Before", "blue", actor).label
    assert label is not None
    job_db.add_job_labels_authorized(
        workspace_id, [first, second], label_id=label["id"], actor=actor
    )
    real_write = job_db.write

    @contextmanager
    def failing_write():
        with real_write() as conn:

            class Conn:
                def execute(self, statement, params=()):
                    cursor = conn.execute(statement, params)
                    if "update job_labels jl set label" in str(statement).lower():
                        raise RuntimeError("injected mirror failure")
                    return cursor

            yield Conn()

    monkeypatch.setattr(job_db, "write", failing_write)
    with pytest.raises(RuntimeError, match="injected mirror failure"):
        job_db.update_workspace_job_label(workspace_id, label["id"], "After", "red", actor)
    monkeypatch.setattr(job_db, "write", real_write)
    current = job_db.list_workspace_job_labels(workspace_id)["labels"][0]
    assert current["name"] == "Before" and current["color"] == "blue"
    assert job_db.list_job_labels(workspace_id, [first, second]) == {
        first: ["Before"],
        second: ["Before"],
    }


def test_scoped_actor_is_refused_even_with_an_admin_user_row(job_db) -> None:
    workspace_id = _workspace(job_db, "catalog-scoped-actor")
    actor = {**_admin(job_db), "actor_scope": "studio_agent"}
    with pytest.raises(ForbiddenError):
        job_db.create_workspace_job_label(workspace_id, "Batch", "blue", actor)
    assert _catalog_count(job_db) == 0


@pytest.mark.parametrize(
    "role,expected", [("viewer", ForbiddenError), ("nonmember", NotFoundError)]
)
def test_viewer_and_nonmember_writes_fail(job_db, role: str, expected: type[Exception]) -> None:
    workspace_id = _workspace(job_db, f"catalog-role-{role}")
    actor = _actor(job_db, workspace_id, role)
    with pytest.raises(expected):
        job_db.create_workspace_job_label(workspace_id, "Batch", "blue", actor)
    assert _catalog_count(job_db) == 0


def test_concurrent_exact_name_create_has_one_winner(job_db) -> None:
    workspace_id = _workspace(job_db, "catalog-concurrent-create")
    actor = _actor(job_db, workspace_id)
    dbs = [JobQueries(job_db.dsn_identity, job_db.jobs_dir) for _ in range(2)]
    barrier = threading.Barrier(2)

    def create(db: JobQueries):
        barrier.wait(timeout=10)
        try:
            return db.create_workspace_job_label(workspace_id, "Batch", "blue", actor)
        except Exception as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(create, dbs))
    assert sum(not isinstance(result, Exception) for result in results) == 1
    assert sum(isinstance(result, ConflictError) for result in results) == 1
    assert _catalog_count(job_db) == 1


@pytest.mark.parametrize("change", ["revoke", "disable"])
def test_role_and_disabled_state_are_rechecked_inside_the_write(
    job_db, monkeypatch, change
) -> None:
    workspace_id = _workspace(job_db, f"catalog-recheck-{change}")
    job_id = _job(job_db, workspace_id, "one")
    actor = _actor(job_db, workspace_id)
    db = JobQueries(job_db.dsn_identity, job_db.jobs_dir)
    lock_attempted = threading.Event()
    allow_lock = threading.Event()
    real_write = db.write

    @contextmanager
    def pausing_write():
        with real_write() as conn:

            class Conn:
                def execute(self, statement, params=()):
                    if "pg_advisory_xact_lock" in str(statement):
                        lock_attempted.set()
                        if not allow_lock.wait(timeout=10):
                            raise TimeoutError("label lock was not released")
                    return conn.execute(statement, params)

            yield Conn()

    monkeypatch.setattr(db, "write", pausing_write)
    outcome: dict[str, object] = {}

    def write() -> None:
        try:
            db.add_job_labels_authorized(workspace_id, [job_id], label="Batch", actor=actor)
        except Exception as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=write)
    thread.start()
    assert lock_attempted.wait(timeout=10)
    if change == "revoke":
        job_db.delete_workspace_member(workspace_id, actor["id"])
    else:
        job_db.update_user(actor["id"], disabled=True)
    allow_lock.set()
    thread.join(timeout=15)
    assert not thread.is_alive()
    assert isinstance(outcome.get("error"), NotFoundError if change == "revoke" else ForbiddenError)
    assert _association_count(job_db) == 0
    assert _catalog_count(job_db) == 0
