"""Schema v62: bind workspace id and workflow key (issue #211).

Workspaces are renamed so ``id == default_workflow_key`` (the key is bound at
creation from v62 on and immutable); never-published workspaces keep their id
and get the key backfilled from it. These tests pin the version record and
cover rename cascades (FK children plus the two unconstrained tables), empty
key backfill, conflict and shared-key fail-fast, and idempotent replay.
"""

from __future__ import annotations

import pytest

from server.app.db.migration_registry import MIGRATIONS
from server.app.db.schema import SCHEMA_VERSION
from server.app.db.transaction import read_connection, write_transaction
from tests.postgres_support import TEST_DATABASE_URL


def _restore_key_column(conn) -> None:
    """Recreate the pre-v91/pre-v113 columns that v62 reads and copies.

    The fresh_schema marker rebuilds the terminal shape afterwards.
    """
    conn.execute(
        "alter table workspaces add column if not exists"
        " default_workflow_key text not null default ''"
    )
    conn.execute(
        "alter table workspaces add column if not exists"
        " default_entity text not null default 'question'"
    )


def _seed_workspace(conn, workspace_id: str, key: str) -> None:
    _restore_key_column(conn)
    conn.execute(
        "insert into workspaces(id, name, default_workflow_key)"
        " values (%s, %s, %s) on conflict do nothing",
        (workspace_id, workspace_id, key),
    )


def test_schema_version_pin() -> None:
    # Check registry/database agreement here. Each migration owns its
    # version-specific assertions; schema_upgrade_parity pins the latest
    # migration's concrete effects and its rewind inventory.
    assert MIGRATIONS[-1].version == SCHEMA_VERSION
    with read_connection(TEST_DATABASE_URL) as conn:
        row = conn.execute(
            "select name from schema_migrations where version=%s", (SCHEMA_VERSION,)
        ).fetchone()
    assert row is not None
    assert row["name"] == MIGRATIONS[-1].name


@pytest.mark.fresh_schema
def test_renames_ids_to_keys_and_cascades_children() -> None:
    with write_transaction(TEST_DATABASE_URL) as conn:
        # Direct-call on a v64 database: the retired default_agent_* and
        # intake_config_json columns are already dropped by the post-chain
        # cleanup, but the v62 migration's insert still references them (they
        # exist on every real pre-v64 database) — restore the pre-v64 shape
        # first.
        for column in (
            "default_agent_provider",
            "default_agent_model",
            "default_agent_thinking",
        ):
            conn.execute(
                f"alter table workspaces add column if not exists {column} text not null default ''"
            )
        conn.execute(
            "alter table workspaces add column if not exists"
            " intake_config_json text not null default '{}'"
        )
        _seed_workspace(conn, "bind-rename-ws", "bind_renamed_flow")
        _seed_workspace(conn, "bind-empty-ws", "")
        # One FK child row and one unconstrained-table row per workspace: the
        # rename must rewrite both (a missed auth_scoped_tokens row would
        # orphan a live credential).
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id)"
            " values ('bind-job-1', 'bind-rename-ws', 'material', 'm1')"
            " on conflict do nothing"
        )
        conn.execute(
            "insert into ops_metric_samples(bucket_start, workspace_id)"
            " values (current_timestamp, 'bind-rename-ws'),"
            " (current_timestamp, 'bind-empty-ws')"
        )
        # A registered worker scoped to the old id: the JSON scope list has no
        # FK, so the migration must rewrite it or the worker stops claiming.
        conn.execute(
            "insert into agent_workers(worker_id, name, runtimes_json, capabilities_json,"
            " models_json, max_concurrency, token_hash, allowed_workspaces_json,"
            " protocol_version, registered_at, last_seen_at)"
            " values ('bind-worker-1', 'Bind Worker', '[]', '[]', '[]', 4, 'x',"
            " '[\"bind-rename-ws\"]', 1, current_timestamp, current_timestamp)"
            " on conflict do nothing"
        )
        conn.execute(
            "insert into package_share_targets(id, source_workspace_id, source_package_id,"
            " workspace_id, generation, status) values ('bind-target-1', 'bind-source-audit', 1,"
            " 'bind-rename-ws', 1, 'active')"
        )
        conn.execute(
            "insert into package_shares(id, source_workspace_id, source_package_id,"
            " target_workspace_id, idempotency_key, request_hash, package_manifest_hash, status,"
            " target_id, target_generation, receipt_json)"
            " values ('bind-share-1', 'bind-source-audit', 1, 'bind-rename-ws',"
            " 'share-key', 'request', 'package', 'ready', 'bind-target-1', 1,"
            ' \'{"manifest_material_id":"bind-manifest"}\')'
        )

    from server.app.db.migrations.workspace_id_key_binding import (
        migrate_workspace_id_key_binding,
    )

    with write_transaction(TEST_DATABASE_URL) as conn:
        migrate_workspace_id_key_binding(conn)

    with read_connection(TEST_DATABASE_URL) as conn:
        ws = {
            row["id"]: row["default_workflow_key"]
            for row in conn.execute("select id, default_workflow_key from workspaces").fetchall()
        }
        job_ws = conn.execute("select workspace_id from jobs where id='bind-job-1'").fetchone()[
            "workspace_id"
        ]
        metric_ws = {
            row["workspace_id"]
            for row in conn.execute(
                "select distinct workspace_id from ops_metric_samples"
                " where workspace_id in ('bind_renamed_flow', 'bind-empty-ws')"
            ).fetchall()
        }
        worker_scope = conn.execute(
            "select allowed_workspaces_json from agent_workers where worker_id='bind-worker-1'"
        ).fetchone()["allowed_workspaces_json"]
        share = conn.execute(
            "select source_workspace_id, target_workspace_id, target_id, target_generation,"
            " receipt_json from package_shares where id='bind-share-1'"
        ).fetchone()
        target = conn.execute(
            "select id, workspace_id, generation from package_share_targets where id='bind-target-1'"
        ).fetchone()
        trigger = conn.execute(
            "select tgenabled from pg_trigger where tgname='package_share_targets_lifecycle'"
        ).fetchone()
    # Renamed workspace: id now equals its key.
    assert "bind-rename-ws" not in ws
    assert ws["bind_renamed_flow"] == "bind_renamed_flow"
    # Never-published workspace: id kept, key backfilled from it.
    assert ws["bind-empty-ws"] == "bind-empty-ws"
    assert job_ws == "bind_renamed_flow"
    assert metric_ws == {"bind_renamed_flow", "bind-empty-ws"}
    assert worker_scope == '["bind_renamed_flow"]'
    assert share["target_workspace_id"] == "bind_renamed_flow"
    assert share["source_workspace_id"] == "bind-source-audit"
    assert share["target_id"] == "bind-target-1"
    assert share["target_generation"] == 1
    assert share["receipt_json"] == '{"manifest_material_id":"bind-manifest"}'
    assert target["workspace_id"] == "bind_renamed_flow"
    assert target["generation"] == 1
    assert trigger["tgenabled"] == "O"
    # Leave the v64 shape behind for the rest of this worker's suite.
    with write_transaction(TEST_DATABASE_URL) as conn:
        for column in (
            "default_agent_provider",
            "default_agent_model",
            "default_agent_thinking",
            "intake_config_json",
        ):
            conn.execute(f"alter table workspaces drop column if exists {column}")


@pytest.mark.fresh_schema
def test_conflicting_target_fails_fast() -> None:
    with write_transaction(TEST_DATABASE_URL) as conn:
        # bind-conflict-a wants id "shared_flow", which bind-conflict-b
        # already occupies: no automatic resolution is safe.
        _seed_workspace(conn, "bind-conflict-a", "shared_flow")
        _seed_workspace(conn, "shared_flow", "shared_flow")

    from server.app.db.migrations.workspace_id_key_binding import (
        migrate_workspace_id_key_binding,
    )

    with (
        pytest.raises(RuntimeError, match="bind-conflict-a -> shared_flow"),
        write_transaction(TEST_DATABASE_URL) as conn,
    ):
        migrate_workspace_id_key_binding(conn)

    # The failed transaction rolled back: neither workspace moved.
    with read_connection(TEST_DATABASE_URL) as conn:
        ids = {
            str(row["id"])
            for row in conn.execute(
                "select id from workspaces where id in ('bind-conflict-a', 'shared_flow')"
            ).fetchall()
        }
    assert ids == {"bind-conflict-a", "shared_flow"}


@pytest.mark.fresh_schema
def test_shared_key_fails_fast() -> None:
    """Two workspaces claiming the same key (legal under v50's free-form
    per-workspace keys) would both rename onto one id — the second parent
    insert hits workspaces_pkey mid-migration. Fail fast instead, naming
    both workspaces so the operator can point them at distinct keys."""
    with write_transaction(TEST_DATABASE_URL) as conn:
        _seed_workspace(conn, "bind-shared-a", "duplicate_flow")
        _seed_workspace(conn, "bind-shared-b", "duplicate_flow")
        # Count rows keyed on (workspace_id, ...): both workspaces renaming
        # onto one id would collide on these composite PKs too, not just on
        # workspaces_pkey.
        for workspace_id in ("bind-shared-a", "bind-shared-b"):
            conn.execute(
                "insert into workspace_job_status_counts(workspace_id, status, cnt)"
                " values (%s, 'done', 1) on conflict do nothing",
                (workspace_id,),
            )

    from server.app.db.migrations.workspace_id_key_binding import (
        migrate_workspace_id_key_binding,
    )

    with (
        pytest.raises(RuntimeError, match="duplicate_flow <- bind-shared-a, bind-shared-b"),
        write_transaction(TEST_DATABASE_URL) as conn,
    ):
        migrate_workspace_id_key_binding(conn)

    # The failed transaction rolled back: neither workspace moved.
    with read_connection(TEST_DATABASE_URL) as conn:
        ids = {
            str(row["id"])
            for row in conn.execute(
                "select id from workspaces where id in ('bind-shared-a', 'bind-shared-b')"
            ).fetchall()
        }
        count_ws = {
            str(row["workspace_id"])
            for row in conn.execute(
                "select distinct workspace_id from workspace_job_status_counts"
                " where workspace_id in ('bind-shared-a', 'bind-shared-b')"
            ).fetchall()
        }
    assert ids == {"bind-shared-a", "bind-shared-b"}
    assert count_ws == {"bind-shared-a", "bind-shared-b"}


@pytest.mark.fresh_schema
def test_illegal_legacy_key_fails_fast() -> None:
    """A legacy key that violates the v62 id contract (e.g. 'team/flow') is
    rejected up front — renaming to it would strand the workspace behind
    URL-addressed routes that can never match."""
    with write_transaction(TEST_DATABASE_URL) as conn:
        _seed_workspace(conn, "bind-illegal-ws", "team/flow")

    from server.app.db.migrations.workspace_id_key_binding import (
        migrate_workspace_id_key_binding,
    )

    with (
        pytest.raises(RuntimeError, match="team/flow"),
        write_transaction(TEST_DATABASE_URL) as conn,
    ):
        migrate_workspace_id_key_binding(conn)

    with read_connection(TEST_DATABASE_URL) as conn:
        row = conn.execute(
            "select id, default_workflow_key from workspaces where id='bind-illegal-ws'"
        ).fetchone()
    assert row is not None and row["default_workflow_key"] == "team/flow"


@pytest.mark.fresh_schema
def test_replay_is_idempotent() -> None:
    from server.app.db.migrations.workspace_id_key_binding import (
        migrate_workspace_id_key_binding,
    )

    with write_transaction(TEST_DATABASE_URL) as conn:
        _seed_workspace(conn, "bind-idem-ws", "")
    for _ in range(2):
        with write_transaction(TEST_DATABASE_URL) as conn:
            migrate_workspace_id_key_binding(conn)

    with read_connection(TEST_DATABASE_URL) as conn:
        bad = conn.execute(
            "select id from workspaces where id <> default_workflow_key"
            " or default_workflow_key = ''"
        ).fetchall()
    assert bad == [], "post-v62 invariant violated: every workspace has id == key"


def test_terminal_shape_has_no_key_column_and_skips() -> None:
    """#211 M3 (v91): the key column is gone on the current shape, and the
    v62 migration's has_column guard makes a replay a no-op there."""
    from server.app.db.migrations.workspace_id_key_binding import (
        migrate_workspace_id_key_binding,
    )

    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute("insert into workspaces(id, name) values ('bind-terminal', 'T')")
        migrate_workspace_id_key_binding(conn)
    with read_connection(TEST_DATABASE_URL) as conn:
        column = conn.execute(
            "select 1 from information_schema.columns where table_schema=current_schema()"
            " and table_name='workspaces' and column_name='default_workflow_key'"
        ).fetchone()
        ids = {row["id"] for row in conn.execute("select id from workspaces").fetchall()}
    assert column is None
    assert "bind-terminal" in ids


@pytest.mark.fresh_schema
def test_v91_upgrade_drops_key_column_and_keeps_rows() -> None:
    """#211 M3: a v90 database (key column present, id == key on every row)
    upgrades to v91 — the column goes, the workspace rows stay, and a second
    init_db is a no-op (the drop is guarded)."""
    from server.app.db.schema import init_db

    with write_transaction(TEST_DATABASE_URL) as conn:
        _seed_workspace(conn, "bind_v90_ws", "bind_v90_ws")
        conn.execute("delete from schema_migrations where version >= 91")
    init_db(TEST_DATABASE_URL)
    init_db(TEST_DATABASE_URL)
    with read_connection(TEST_DATABASE_URL) as conn:
        column = conn.execute(
            "select 1 from information_schema.columns where table_schema=current_schema()"
            " and table_name='workspaces' and column_name='default_workflow_key'"
        ).fetchone()
        ids = {row["id"] for row in conn.execute("select id from workspaces").fetchall()}
        recorded = conn.execute("select name from schema_migrations where version=91").fetchone()
    assert column is None
    assert "bind_v90_ws" in ids
    assert recorded is not None and recorded["name"] == "retire_default_workflow_key"


@pytest.mark.fresh_schema
def test_v91_upgrade_drops_quality_batch_key_column() -> None:
    """#211 M3 (codex R2 on #1032): quality_sample_batches.workflow_key was a
    writable second workflow identifier; v91 drops it on upgrade, keeps the
    batch rows, and the terminal shape never creates it."""
    from server.app.db.schema import init_db

    def _column(conn):
        return conn.execute(
            "select 1 from information_schema.columns where table_schema=current_schema()"
            " and table_name='quality_sample_batches' and column_name='workflow_key'"
        ).fetchone()

    with read_connection(TEST_DATABASE_URL) as conn:
        assert _column(conn) is None
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute(
            "alter table quality_sample_batches"
            " add column if not exists workflow_key text not null default ''"
        )
        conn.execute("insert into workspaces(id, name) values ('bind_qb_ws', 'Q')")
        conn.execute(
            "insert into quality_sample_batches(id, workspace_id, sample_size, workflow_key)"
            " values ('qb-1', 'bind_qb_ws', 1, 'bind_qb_ws')"
        )
        conn.execute("delete from schema_migrations where version >= 91")
    init_db(TEST_DATABASE_URL)
    with read_connection(TEST_DATABASE_URL) as conn:
        assert _column(conn) is None
        batch = conn.execute("select id from quality_sample_batches where id='qb-1'").fetchone()
    assert batch is not None
