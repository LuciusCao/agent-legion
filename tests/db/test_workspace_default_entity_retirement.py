"""Schema v113 retires the workspace default entity without touching history."""

from __future__ import annotations

import pytest

from server.app.db.migration_registry import MIGRATIONS
from server.app.db.migrations.workspace_default_entity_retirement import (
    migrate_workspace_default_entity_retirement,
)
from server.app.db.migrations.workspace_id_key_binding import (
    migrate_workspace_id_key_binding,
)
from server.app.db.schema import SCHEMA_VERSION, init_db
from server.app.db.transaction import read_connection, write_transaction
from tests.postgres_support import TEST_DATABASE_URL

pytestmark = pytest.mark.fresh_schema


def _has_legacy_column(conn) -> bool:
    return (
        conn.execute(
            "select 1 from information_schema.columns where table_schema=current_schema()"
            " and table_name='workspaces' and column_name='default_entity'"
        ).fetchone()
        is not None
    )


def _restore_v62_workspace_shape(conn) -> None:
    conn.execute(
        "alter table workspaces add column if not exists"
        " default_workflow_key text not null default ''"
    )
    conn.execute(
        "alter table workspaces add column if not exists"
        " default_entity text not null default 'question'"
    )
    conn.execute(
        "alter table workspaces add column if not exists"
        " intake_config_json text not null default '{}'"
    )
    for column in (
        "default_agent_provider",
        "default_agent_model",
        "default_agent_thinking",
    ):
        conn.execute(
            f"alter table workspaces add column if not exists {column} text not null default ''"
        )


def test_fresh_terminal_shape_drops_default_entity() -> None:
    assert SCHEMA_VERSION == 122
    assert any(migration.name == "workspace_default_entity_retirement" for migration in MIGRATIONS)
    with read_connection(TEST_DATABASE_URL) as conn:
        assert not _has_legacy_column(conn)


def test_v62_legacy_chain_reads_the_column_before_v113_drops_it() -> None:
    with write_transaction(TEST_DATABASE_URL) as conn:
        _restore_v62_workspace_shape(conn)
        conn.execute(
            "insert into workspaces(id, name, default_workflow_key, default_entity)"
            " values ('legacy-id', 'Legacy', 'legacy_flow', 'knowledge')"
        )

        migrate_workspace_id_key_binding(conn)
        copied = conn.execute(
            "select default_entity from workspaces where id='legacy_flow'"
        ).fetchone()
        assert copied is not None and copied["default_entity"] == "knowledge"

        migrate_workspace_default_entity_retirement(conn)
        assert not _has_legacy_column(conn)
        renamed = conn.execute("select id from workspaces where id='legacy_flow'").fetchone()
        assert renamed is not None


def test_v112_upgrade_is_repeatable_and_preserves_frozen_execution_history() -> None:
    queue_payload = '{"entity":"knowledge","source_kind":"direct_ids","frozen":true}'
    input_snapshot = '{"entity_type":"knowledge","external_id":"K-1"}'
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute(
            "alter table workspaces add column if not exists"
            " default_entity text not null default 'question'"
        )
        conn.execute(
            "insert into workspaces(id, name, default_entity)"
            " values ('legacy-ws', 'Legacy', 'knowledge')"
        )
        conn.execute(
            "insert into runs(id, workspace_id, source_kind, status, queue_payload_json)"
            " values ('legacy-run', 'legacy-ws', 'direct_ids', 'queued', %s)",
            (queue_payload,),
        )
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id, run_id, input_json)"
            " values ('legacy-job', 'legacy-ws', 'knowledge', 'K-1', 'legacy-run', %s)",
            (input_snapshot,),
        )
        conn.execute("delete from schema_migrations where version>=113")

    init_db(TEST_DATABASE_URL)
    init_db(TEST_DATABASE_URL)
    with write_transaction(TEST_DATABASE_URL) as conn:
        migrate_workspace_default_entity_retirement(conn)

    with read_connection(TEST_DATABASE_URL) as conn:
        assert not _has_legacy_column(conn)
        run = conn.execute(
            "select status, queue_payload_json from runs where id='legacy-run'"
        ).fetchone()
        job = conn.execute(
            "select source_type, input_json from jobs where id='legacy-job'"
        ).fetchone()
        workspace = conn.execute("select id from workspaces where id='legacy-ws'").fetchone()
        migration = conn.execute("select name from schema_migrations where version=113").fetchone()

    assert run is not None and run["status"] == "queued"
    assert run["queue_payload_json"] == queue_payload
    assert job is not None and job["source_type"] == "knowledge"
    assert job["input_json"] == input_snapshot
    assert workspace is not None
    assert migration is not None and migration["name"] == "workspace_default_entity_retirement"
