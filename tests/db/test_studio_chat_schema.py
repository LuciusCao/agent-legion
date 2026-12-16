"""Schema v43: studio chat session/message tables (ACP conversation backend)."""

from __future__ import annotations

import pytest

from server.app.db.migration_registry import MIGRATIONS
from server.app.db.schema import SCHEMA_VERSION, init_db
from server.app.db.transaction import read_connection, write_transaction
from tests.postgres_support import TEST_DATABASE_URL


def _columns(conn, table: str) -> set[str]:
    return {
        row["column_name"]
        for row in conn.execute(
            "select column_name from information_schema.columns"
            " where table_schema=current_schema() and table_name=%s",
            (table,),
        ).fetchall()
    }


def test_schema_v57_recorded() -> None:
    """Latest-migration record pin (moved from
    tests/db/test_job_node_status_counts_migration.py, v56)."""
    # Check that a fresh schema records the current registry tail.
    with read_connection(TEST_DATABASE_URL) as conn:
        row = conn.execute(
            "select name from schema_migrations where version=%s", (SCHEMA_VERSION,)
        ).fetchone()
    assert row is not None
    assert row["name"] == MIGRATIONS[-1].name


def test_studio_chat_tables_exist() -> None:
    # The autouse fixture already ran init_db at the current SCHEMA_VERSION.
    with read_connection(TEST_DATABASE_URL) as conn:
        session_columns = _columns(conn, "studio_chat_sessions")
        message_columns = _columns(conn, "studio_chat_messages")
    assert {
        "id",
        "workspace_id",
        "home_workspace_id",
        "home_generation",
        "startup_attempt_id",
        "user_id",
        "agent_id",
        "title",
        "status",
        "acp_session_id",
        "capability_snapshot_json",
        "allow_all_permissions",
        "mcp_status",
        "selected_node_key",
        "draft_yaml",
        "session_modes_json",
        "config_options_json",
        "usage_json",
        "compacting",
        "error_detail",
        "created_at",
        "updated_at",
        "closed_at",
        "deleted_at",
        "archived_at",
    } == session_columns
    assert {"id", "seq", "session_id", "kind", "role", "content_json", "created_at"} == (
        message_columns
    )


@pytest.mark.fresh_schema
def test_v56_database_gains_draft_yaml_via_init_db() -> None:
    # Pre-v57 databases have the sessions table without the draft column;
    # init_db replays the schema file whose alter statement adds it.
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute("delete from schema_migrations where version=%s", (SCHEMA_VERSION,))
        conn.execute("alter table studio_chat_sessions drop column draft_yaml")

    init_db(TEST_DATABASE_URL)

    with read_connection(TEST_DATABASE_URL) as conn:
        assert "draft_yaml" in _columns(conn, "studio_chat_sessions")
        migration = conn.execute(
            "select name from schema_migrations where version=%s", (SCHEMA_VERSION,)
        ).fetchone()
        assert migration is not None
        assert migration["name"] == MIGRATIONS[-1].name


@pytest.mark.fresh_schema
def test_v42_database_upgrades_via_init_db() -> None:
    # Reproduce the real upgrade path: a database that applied v42 has no
    # studio chat tables and no current schema_migrations row, so init_db
    # replays the whole schema file — the file's own create-if-not-exists
    # statements must create the tables (the migrations module replays the
    # same DDL as the idempotent fallback).
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute("delete from schema_migrations where version >= 117")
        # v76's studio_publish_requests references studio_chat_sessions; drop
        # it before the sessions table (the schema replay recreates all three).
        conn.execute("drop table if exists studio_publish_requests")
        conn.execute("drop table if exists studio_chat_messages")
        conn.execute("drop table if exists studio_chat_home_switches")
        conn.execute("drop table if exists studio_chat_sessions")
        conn.execute("insert into users(id, username) values ('u-legacy', 'legacy-user')")
        conn.execute(
            # v62 invariant: id == key (the migration renames mismatched ids,
            # so seed rows that already satisfy it keep their ids stable).
            "insert into workspaces(id, name) values ('demo_workflow', 'legacy-ws')"
        )

    init_db(TEST_DATABASE_URL)

    with read_connection(TEST_DATABASE_URL) as conn:
        assert "status" in _columns(conn, "studio_chat_sessions")
        assert "seq" in _columns(conn, "studio_chat_messages")
        migration = conn.execute(
            "select name from schema_migrations where version=%s", (SCHEMA_VERSION,)
        ).fetchone()
        assert migration is not None
        assert migration["name"] == MIGRATIONS[-1].name

    # Rows written through the new tables survive a replay (init_db runs at
    # every backend startup).
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute(
            "insert into studio_chat_sessions(id, workspace_id, home_workspace_id, user_id, agent_id)"
            " values ('s-1', 'demo_workflow', 'demo_workflow', 'u-legacy', 'fake-agent')"
        )
        conn.execute(
            "insert into studio_chat_messages(id, session_id, kind, role)"
            " values ('m-1', 's-1', 'text', 'user')"
        )
    init_db(TEST_DATABASE_URL)
    with read_connection(TEST_DATABASE_URL) as conn:
        row = conn.execute("select seq from studio_chat_messages where id='m-1'").fetchone()
    assert row is not None and row["seq"] >= 1


@pytest.mark.fresh_schema
def test_v73_database_gains_agent_config_columns_via_init_db() -> None:
    # Pre-v74 databases lack the agent config mirrors (#368); init_db replays
    # the schema file whose ALTERs add both columns.
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute("delete from schema_migrations where version=%s", (SCHEMA_VERSION,))
        conn.execute("alter table studio_chat_sessions drop column session_modes_json")
        conn.execute("alter table studio_chat_sessions drop column config_options_json")

    init_db(TEST_DATABASE_URL)

    with read_connection(TEST_DATABASE_URL) as conn:
        columns = _columns(conn, "studio_chat_sessions")
        assert "session_modes_json" in columns
        assert "config_options_json" in columns


@pytest.mark.fresh_schema
def test_v82_database_gains_context_health_columns_via_init_db() -> None:
    # Pre-v83 databases lack the context-health mirrors (#694); init_db
    # replays the schema file whose ALTER adds both columns. SCHEMA_VERSION
    # is v86 now: deleting the v83+ rows makes init_db's high-water skip
    # (max applied 82 < 83) still trigger the replay, so the DDL path under
    # test is unchanged.
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute("delete from schema_migrations where version >= 83")
        conn.execute("alter table studio_chat_sessions drop column usage_json")
        conn.execute("alter table studio_chat_sessions drop column compacting")

    init_db(TEST_DATABASE_URL)

    with read_connection(TEST_DATABASE_URL) as conn:
        columns = _columns(conn, "studio_chat_sessions")
        assert "usage_json" in columns
        assert "compacting" in columns


@pytest.mark.fresh_schema
def test_v94_database_gains_draft_message_kind_via_init_db() -> None:
    """v95 (#1123): the kind check widens with 'draft' (synthetic draft_saved
    card events). The v45 precedent applies to CHECK widenings that guard
    existing rows: BOTH the schema file's replay DDL and the migration carry
    the widened list (codex #1240 a87b0ea9e 轮 P1 — a replay with the narrow
    list would validate existing draft rows and fail). Here the migration is
    pinned as a widening path: restore the old constraint, roll back the v95
    record, and replay."""
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute("delete from schema_migrations where version >= 95")
        conn.execute(
            "alter table studio_chat_messages drop constraint if exists"
            " studio_chat_messages_kind_check"
        )
        conn.execute(
            "alter table studio_chat_messages add constraint studio_chat_messages_kind_check"
            " check(kind in ('text', 'tool_call', 'plan', 'permission', 'status', 'thought'))"
        )
        conn.execute("insert into users(id, username) values ('u-legacy', 'legacy-user')")
        conn.execute("insert into workspaces(id, name) values ('demo_workflow', 'legacy-ws')")
        conn.execute(
            "insert into studio_chat_sessions(id, workspace_id, home_workspace_id, user_id, agent_id)"
            " values ('s-v95', 'demo_workflow', 'demo_workflow', 'u-legacy', 'fake-agent')"
        )

    # Pre-migration the constraint still rejects 'draft' — the replay below is
    # the only widening path (mutation pin: without it this insert keeps failing).
    with (
        pytest.raises(Exception, match="kind_check"),
        write_transaction(TEST_DATABASE_URL) as conn,
    ):
        conn.execute(
            "insert into studio_chat_messages(id, session_id, kind, role)"
            " values ('m-v95-pre', 's-v95', 'draft', 'agent')"
        )

    init_db(TEST_DATABASE_URL)

    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute(
            "insert into studio_chat_messages(id, session_id, kind, role)"
            " values ('m-v95', 's-v95', 'draft', 'agent')"
        )
        row = conn.execute("select name from schema_migrations where version=%s", (95,)).fetchone()
    assert row is not None and row["name"] == "studio_chat_message_draft_kind"


@pytest.mark.fresh_schema
def test_v95_database_with_draft_rows_survives_upgrade_replay() -> None:
    """codex #1240（a87b0ea9e 轮 P1）：基线重放与既有 draft 行共存。

    init_db 的升级路径先整卷重放 postgres_schema.sql 再跑增量迁移
    （schema.py）；若基线的 kind CHECK 仍停在 'thought'，重放段的
    drop+add 会立刻拿旧约束校验既有行——v95 之后写过 draft 行的库在
    升级到任何后续版本时直接死在重放阶段，根本走不到 v95 迁移。
    模拟「已写 draft 行的 v95 → 下一版本」：抹掉 v95 记录（重放触发条件
    与真实升级一致）后 init_db 必须成功且行保留。"""
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute("insert into users(id, username) values ('u-legacy', 'legacy-user')")
        conn.execute("insert into workspaces(id, name) values ('demo_workflow', 'legacy-ws')")
        conn.execute(
            "insert into studio_chat_sessions(id, workspace_id, home_workspace_id, user_id, agent_id)"
            " values ('s-v95', 'demo_workflow', 'demo_workflow', 'u-legacy', 'fake-agent')"
        )
        conn.execute(
            "insert into studio_chat_messages(id, session_id, kind, role)"
            " values ('m-draft', 's-v95', 'draft', 'agent')"
        )
        conn.execute("delete from schema_migrations where version >= 95")

    init_db(TEST_DATABASE_URL)

    with read_connection(TEST_DATABASE_URL) as conn:
        row = conn.execute("select kind from studio_chat_messages where id='m-draft'").fetchone()
    assert row is not None and row["kind"] == "draft"
