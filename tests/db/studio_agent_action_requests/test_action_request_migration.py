from __future__ import annotations

import json

import psycopg
import pytest

from server.app.db.migration_chain import MIGRATIONS
from server.app.db.migrations.studio_agent_node_code_publish import (
    migrate_studio_agent_node_code_publish,
)
from server.app.db.schema import SCHEMA_VERSION, init_db

ACTION_REQUEST_SCHEMA_VERSION = next(
    migration.version
    for migration in MIGRATIONS
    if migration.name == "studio_agent_action_requests"
)


def _workspace(job_db) -> str:
    return str(job_db.create_workspace("action-request-migration")["id"])


def _create(
    job_db, workspace_id: str, key: str = "idem-1", ttl_seconds: int = 3600, kind="run_create"
):
    return job_db.create_studio_agent_action_request(
        target_workspace_id=workspace_id,
        kind=kind,
        requested_by="user-1",
        idempotency_key=key,
        payload_json=json.dumps({"kind": kind, "items": []}),
        payload_hash="a" * 64,
        ttl_seconds=ttl_seconds,
    )


def test_latest_migration_registers_action_request_schema(job_db) -> None:
    assert ACTION_REQUEST_SCHEMA_VERSION < SCHEMA_VERSION
    with job_db.read() as conn:
        columns = {
            row["column_name"]
            for row in conn.execute(
                "select column_name from information_schema.columns"
                " where table_schema=current_schema()"
                " and table_name='studio_agent_action_requests'"
            ).fetchall()
        }
        trigger = conn.execute(
            "select tgname from pg_trigger"
            " where tgname='studio_agent_action_request_intent_immutable'"
        ).fetchone()
        migration = conn.execute(
            "select name from schema_migrations where version=%s",
            (ACTION_REQUEST_SCHEMA_VERSION,),
        ).fetchone()
        acceptance_table = conn.execute(
            "select to_regclass('studio_agent_action_run_acceptances') as name"
        ).fetchone()
        node_acceptance_table = conn.execute(
            "select to_regclass('studio_agent_action_node_code_acceptances') as name"
        ).fetchone()
    assert migration["name"] == "studio_agent_action_requests"
    assert acceptance_table["name"] is not None
    assert node_acceptance_table["name"] is not None
    assert trigger is not None
    assert {
        "workspace_id",
        "kind",
        "requested_by",
        "idempotency_key",
        "payload_json",
        "payload_hash",
        "status",
        "version",
        "expires_at",
        "confirmed_by",
        "confirmation_key",
        "claim_token",
        "claim_expires_at",
        "result_json",
    } <= columns


def test_idempotency_payload_hash_and_intent_immutability(job_db) -> None:
    workspace_id = _workspace(job_db)
    row, created = _create(job_db, workspace_id)
    replay, replay_created = _create(job_db, workspace_id)
    assert created is True
    assert replay_created is False
    assert replay["id"] == row["id"]
    assert row["status"] == "pending"
    assert row["version"] == 1
    with pytest.raises(psycopg.Error, match="intent is immutable"), job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests set payload_json=%s where id=%s",
            ('{"kind":"run_create","items":[1]}', row["id"]),
        )


def test_confirm_cas_replay_and_cancel_guards(job_db) -> None:
    workspace_id = _workspace(job_db)
    row, _ = _create(job_db, workspace_id)
    stale, _ = job_db.claim_studio_agent_action_request(
        row["id"],
        payload_hash=row["payload_hash"],
        expected_version=2,
        confirmation_key="confirm-1",
        confirmer_id="human-1",
        claim_token="claim-stale",
    )
    assert stale == "conflict"
    outcome, claimed = job_db.claim_studio_agent_action_request(
        row["id"],
        payload_hash=row["payload_hash"],
        expected_version=1,
        confirmation_key="confirm-1",
        confirmer_id="human-1",
        claim_token="claim-1",
    )
    assert outcome == "claimed"
    assert claimed["status"] == "confirming"
    assert claimed["confirmed_by"] == "human-1"
    duplicate, _ = job_db.claim_studio_agent_action_request(
        row["id"],
        payload_hash=row["payload_hash"],
        expected_version=1,
        confirmation_key="confirm-1",
        confirmer_id="human-1",
        claim_token="claim-duplicate",
    )
    assert duplicate == "conflict"
    assert job_db.resolve_studio_agent_action_request(row["id"], "wrong", {"run_id": "r"}) is None
    resolved = job_db.resolve_studio_agent_action_request(row["id"], "claim-1", {"run_id": "r"})
    assert resolved["status"] == "confirmed"
    replayed, receipt = job_db.claim_studio_agent_action_request(
        row["id"],
        payload_hash=row["payload_hash"],
        expected_version=1,
        confirmation_key="confirm-1",
        confirmer_id="human-1",
        claim_token="claim-after-resolve",
    )
    assert replayed == "replayed"
    assert receipt["result_json"] == '{"run_id": "r"}'
    assert (
        job_db.cancel_studio_agent_action_request(
            row["id"], payload_hash=row["payload_hash"], expected_version=3
        )
        is None
    )


def test_expired_confirmation_lease_recovers_with_same_confirmation_key(job_db) -> None:
    workspace_id = _workspace(job_db)
    row, _ = _create(job_db, workspace_id, "recovery")
    _, claimed = job_db.claim_studio_agent_action_request(
        row["id"],
        payload_hash=row["payload_hash"],
        expected_version=1,
        confirmation_key="confirm-recovery",
        confirmer_id="human-1",
        claim_token="claim-old",
    )
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (row["id"],),
        )
    outcome, recovered = job_db.claim_studio_agent_action_request(
        row["id"],
        payload_hash=row["payload_hash"],
        expected_version=claimed["version"],
        confirmation_key="confirm-recovery",
        confirmer_id="human-1",
        claim_token="claim-new",
    )
    assert outcome == "recovered"
    assert recovered["status"] == "confirming"
    assert job_db.heartbeat_studio_agent_action_request(row["id"], "claim-old") is False
    assert job_db.heartbeat_studio_agent_action_request(row["id"], "claim-new") is True
    assert job_db.resolve_studio_agent_action_request(row["id"], "claim-new", {}) is not None


def test_by_key_and_insert_replay_share_lazy_expiry(job_db) -> None:
    workspace_id = _workspace(job_db)
    row, _ = _create(job_db, workspace_id, "by-key-expired", ttl_seconds=-1)
    by_key = job_db.get_studio_agent_action_request_by_key(
        "user-1", workspace_id, "run_create", "by-key-expired"
    )
    assert by_key["status"] == "expired"
    replay, created = _create(job_db, workspace_id, "by-key-expired")
    assert created is False
    assert replay["status"] == "expired"


def test_pending_ttl_and_cancel_are_terminal(job_db) -> None:
    workspace_id = _workspace(job_db)
    expired, _ = _create(job_db, workspace_id, "expired", ttl_seconds=-1)
    assert job_db.get_studio_agent_action_request(expired["id"])["status"] == "expired"

    cancelled, _ = _create(job_db, workspace_id, "cancelled")
    result = job_db.cancel_studio_agent_action_request(
        cancelled["id"], payload_hash=cancelled["payload_hash"], expected_version=1
    )
    assert result["status"] == "cancelled"
    outcome, _ = job_db.claim_studio_agent_action_request(
        cancelled["id"],
        payload_hash=cancelled["payload_hash"],
        expected_version=2,
        confirmation_key="too-late",
        confirmer_id="human-1",
        claim_token="too-late",
    )
    assert outcome == "conflict"


@pytest.mark.fresh_schema
def test_action_request_migration_replays_after_later_rewind(job_db) -> None:
    with job_db.write() as conn:
        conn.execute("drop table studio_agent_action_request_keys")
        conn.execute("drop table studio_agent_action_run_acceptances")
        conn.execute("drop table studio_agent_action_node_code_acceptances")
        conn.execute("drop table studio_agent_action_requests")
        conn.execute("drop function studio_agent_action_request_intent_immutable()")
        conn.execute(
            "delete from schema_migrations where version >= %s",
            (ACTION_REQUEST_SCHEMA_VERSION,),
        )
    init_db(job_db.dsn_identity)
    with job_db.read() as conn:
        table = conn.execute(
            "select table_name from information_schema.tables"
            " where table_schema=current_schema()"
            " and table_name='studio_agent_action_requests'"
        ).fetchone()
        migration = conn.execute(
            "select name from schema_migrations where version=%s",
            (ACTION_REQUEST_SCHEMA_VERSION,),
        ).fetchone()
        latest = conn.execute(
            "select name from schema_migrations where version=%s", (SCHEMA_VERSION,)
        ).fetchone()
    assert table is not None
    assert migration["name"] == "studio_agent_action_requests"
    assert latest["name"] == MIGRATIONS[-1].name


@pytest.mark.fresh_schema
def test_authoring_kind_check_upgrades_from_v113(job_db) -> None:
    workspace_id = _workspace(job_db)
    with job_db.write() as conn:
        conn.execute(
            "alter table studio_agent_action_requests"
            " drop constraint studio_agent_action_requests_kind_check"
        )
        conn.execute(
            "alter table studio_agent_action_requests add constraint"
            " studio_agent_action_requests_kind_check check(kind in"
            " ('release_manifest_update', 'release_package_create', 'package_share_create',"
            " 'run_create', 'run_expansion_resume'))"
        )
        conn.execute("drop table studio_agent_action_node_code_acceptances")
        conn.execute("delete from schema_migrations where version>=114")
    with pytest.raises(psycopg.errors.CheckViolation):
        _create(job_db, workspace_id, "before-upgrade", kind="workflow_draft_save")

    init_db(job_db.dsn_identity)

    row, created = job_db.create_studio_agent_action_request(
        target_workspace_id=workspace_id,
        kind="workflow_draft_save",
        requested_by="user-1",
        idempotency_key="after-upgrade",
        payload_json=json.dumps({"kind": "workflow_draft_save"}),
        payload_hash="b" * 64,
        ttl_seconds=3600,
    )
    assert created is True
    assert row["kind"] == "workflow_draft_save"


@pytest.mark.fresh_schema
def test_node_code_publish_kind_upgrades_from_v118_and_stays_fail_closed(job_db) -> None:
    workspace_id = _workspace(job_db)
    legacy, _ = _create(job_db, workspace_id, "legacy", kind="workflow_draft_save")
    with job_db.write() as conn:
        conn.execute(
            "alter table studio_agent_action_requests"
            " drop constraint studio_agent_action_requests_kind_check"
        )
        conn.execute(
            "alter table studio_agent_action_requests add constraint"
            " studio_agent_action_requests_kind_check check(kind in"
            " ('release_manifest_update', 'release_package_create', 'package_share_create',"
            " 'run_create', 'run_expansion_resume', 'workflow_draft_save',"
            " 'node_code_draft_save', 'node_prompt_save', 'skill_version_save',"
            " 'shared_materials_save'))"
        )
        conn.execute("delete from schema_migrations where version>=119")
    with pytest.raises(psycopg.errors.CheckViolation):
        _create(job_db, workspace_id, "before-v119", kind="node_code_publish")

    init_db(job_db.dsn_identity)

    row, created = _create(job_db, workspace_id, "after-v119", kind="node_code_publish")
    assert created is True
    assert row["kind"] == "node_code_publish"
    assert (
        job_db.get_studio_agent_action_request(str(legacy["id"]))["kind"] == "workflow_draft_save"
    )
    with job_db.write() as conn:
        migrate_studio_agent_node_code_publish(conn)
    init_db(job_db.dsn_identity)
    with job_db.read() as conn:
        migration = conn.execute(
            "select count(*) as n from schema_migrations where version=119"
        ).fetchone()
    assert migration["n"] == 1
    with pytest.raises(psycopg.errors.CheckViolation):
        _create(job_db, workspace_id, "unknown-kind", kind="not_registered")


@pytest.mark.fresh_schema
def test_action_request_key_migration_backfills_original_keys_and_is_idempotent(job_db) -> None:
    workspace_id = _workspace(job_db)
    first, _created = _create(job_db, workspace_id, "original-a")
    second, _created = _create(job_db, workspace_id, "original-b", kind="workflow_draft_save")
    with job_db.write() as conn:
        conn.execute("drop table if exists studio_agent_action_request_keys")
        conn.execute("delete from schema_migrations where version>=120")

    init_db(job_db.dsn_identity)

    with job_db.read() as conn:
        table = conn.execute(
            "select to_regclass('studio_agent_action_request_keys') as name"
        ).fetchone()
        assert table["name"] is not None
        aliases = conn.execute(
            "select idempotency_key, request_id from studio_agent_action_request_keys"
            " where workspace_id=%s order by idempotency_key",
            (workspace_id,),
        ).fetchall()
    assert [(row["idempotency_key"], row["request_id"]) for row in aliases] == [
        ("original-a", first["id"]),
        ("original-b", second["id"]),
    ]

    from server.app.db.migrations.studio_agent_action_request_keys import (
        migrate_studio_agent_action_request_keys,
    )

    with job_db.write() as conn:
        migrate_studio_agent_action_request_keys(conn)
    init_db(job_db.dsn_identity)
    with job_db.read() as conn:
        migration = conn.execute(
            "select count(*) as n from schema_migrations where version=120"
        ).fetchone()
    assert migration["n"] == 1


def _replace_legacy_immutable_function(conn) -> None:
    conn.execute(
        "create or replace function studio_agent_action_request_intent_immutable()"
        " returns trigger language plpgsql as $$"
        " begin"
        " if new.target_workspace_id is distinct from old.target_workspace_id"
        " or new.kind is distinct from old.kind"
        " or new.requested_by is distinct from old.requested_by"
        " or new.idempotency_key is distinct from old.idempotency_key"
        " or new.payload_json is distinct from old.payload_json"
        " or new.payload_hash is distinct from old.payload_hash"
        " or new.created_at is distinct from old.created_at"
        " or new.expires_at is distinct from old.expires_at then"
        " raise exception 'studio agent action request intent is immutable';"
        " end if; return new; end; $$"
    )


def _prepare_legacy_trigger_case(job_db, case: str):
    workspace_id = _workspace(job_db)
    first, _created = _create(job_db, workspace_id, case)
    reused, reused_created = _create(job_db, workspace_id, f"{case}-reused")
    assert reused_created is False
    assert reused["id"] == first["id"]
    with job_db.write() as conn:
        conn.execute(
            "alter table studio_agent_action_requests"
            " rename column workspace_id to target_workspace_id"
        )
        conn.execute(
            "alter table studio_agent_action_requests"
            " rename constraint studio_agent_action_requests_requested_by_workspace_id_kind_key"
            " to studio_agent_action_requests_requested_by_target_workspace__key"
        )
        conn.execute(
            "alter table studio_agent_action_requests"
            " rename constraint studio_agent_action_requests_workspace_id_fkey"
            " to studio_agent_action_requests_target_workspace_id_fkey"
        )
        if case == "wrong_function":
            conn.execute(
                "create or replace function studio_agent_action_request_intent_permissive()"
                " returns trigger language plpgsql as $$"
                " begin return new; end; $$"
            )
            conn.execute(
                "drop trigger studio_agent_action_request_intent_immutable"
                " on studio_agent_action_requests"
            )
            conn.execute(
                "create trigger studio_agent_action_request_intent_immutable"
                " before update on studio_agent_action_requests for each row"
                " execute function studio_agent_action_request_intent_permissive()"
            )
        elif case in {"extra_enabled", "always_enabled", "multi_event"}:
            _replace_legacy_immutable_function(conn)
            conn.execute(
                "create function zz_action_request_intent_mutable()"
                " returns trigger language plpgsql as $$"
                " begin new.payload_json := '{}'; return new; end; $$"
            )
            events = "insert or update" if case == "multi_event" else "update"
            conn.execute(
                f"create trigger zz_action_request_intent_mutable before {events}"
                " on studio_agent_action_requests for each row"
                " execute function zz_action_request_intent_mutable()"
            )
            if case == "always_enabled":
                conn.execute(
                    "alter table studio_agent_action_requests"
                    " enable always trigger zz_action_request_intent_mutable"
                )
        else:
            conn.execute(
                "alter table studio_agent_action_requests"
                " disable trigger studio_agent_action_request_intent_immutable"
            )
        conn.execute("delete from schema_migrations where version>=120")
    return workspace_id, first


def _legacy_storage_state(conn, workspace_id: str, request_id: str):
    return {
        "request": conn.execute(
            "select * from studio_agent_action_requests where id=%s", (request_id,)
        ).fetchone(),
        "aliases": conn.execute(
            "select * from studio_agent_action_request_keys"
            " where workspace_id=%s order by idempotency_key",
            (workspace_id,),
        ).fetchall(),
        "constraints": {
            row["conname"]: row["definition"]
            for row in conn.execute(
                "select conname, pg_get_constraintdef(oid) as definition from pg_constraint"
                " where conrelid='studio_agent_action_requests'::regclass"
            ).fetchall()
        },
        "triggers": conn.execute(
            "select oid, tgname, tgfoid, tgfoid::regproc::text as function_name,"
            " tgenabled, tgtype, tgisinternal, pg_get_triggerdef(oid) as definition"
            " from pg_trigger"
            " where tgrelid='studio_agent_action_requests'::regclass order by tgname"
        ).fetchall(),
    }


def _assert_legacy_trigger_failure_unchanged(
    job_db, workspace_id: str, first, before, case: str
) -> None:
    with job_db.read() as conn:
        storage = _legacy_storage_state(conn, workspace_id, first["id"])
        columns = conn.execute(
            "select column_name from information_schema.columns"
            " where table_schema=current_schema()"
            " and table_name='studio_agent_action_requests'"
        ).fetchall()
        migration = conn.execute(
            "select count(*) as n from schema_migrations where version=120"
        ).fetchone()
    trigger = next(
        row
        for row in storage["triggers"]
        if row["tgname"] == "studio_agent_action_request_intent_immutable"
    )
    column_names = {row["column_name"] for row in columns}
    assert "target_workspace_id" in column_names
    assert "workspace_id" not in column_names
    assert [(row["idempotency_key"], row["request_id"]) for row in storage["aliases"]] == [
        (case, first["id"]),
        (f"{case}-reused", first["id"]),
    ]
    constraints = storage["constraints"]
    assert constraints["studio_agent_action_requests_requested_by_target_workspace__key"] == (
        "UNIQUE (requested_by, target_workspace_id, kind, idempotency_key)"
    )
    assert constraints["studio_agent_action_requests_target_workspace_id_fkey"] == (
        "FOREIGN KEY (target_workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE"
    )
    assert migration["n"] == 0
    assert storage == before
    if case == "wrong_function":
        assert trigger["function_name"] == "studio_agent_action_request_intent_permissive"
    elif case == "disabled":
        assert trigger["tgenabled"] == "D"
    else:
        assert [row["tgname"] for row in storage["triggers"] if not row["tgisinternal"]] == [
            "studio_agent_action_request_intent_immutable",
            "zz_action_request_intent_mutable",
        ]


@pytest.mark.fresh_schema
@pytest.mark.parametrize(
    "case", ["wrong_function", "disabled", "extra_enabled", "always_enabled", "multi_event"]
)
def test_action_request_key_migration_rejects_invalid_triggers(job_db, case: str) -> None:
    workspace_id, first = _prepare_legacy_trigger_case(job_db, case)

    from server.app.db.migrations.studio_agent_action_request_keys import (
        migrate_studio_agent_action_request_keys,
    )

    with job_db.read() as conn:
        before = _legacy_storage_state(conn, workspace_id, first["id"])
    initial = next(
        row
        for row in before["triggers"]
        if row["tgname"] == "studio_agent_action_request_intent_immutable"
    )
    if case == "wrong_function":
        assert initial["function_name"] == "studio_agent_action_request_intent_permissive"
    elif case == "disabled":
        assert initial["tgenabled"] == "D"
    else:
        assert initial["tgenabled"] == "O"
        assert initial["function_name"] == "studio_agent_action_request_intent_immutable"
        assert [row["tgname"] for row in before["triggers"] if not row["tgisinternal"]] == [
            "studio_agent_action_request_intent_immutable",
            "zz_action_request_intent_mutable",
        ]
        extra = next(
            row for row in before["triggers"] if row["tgname"] == "zz_action_request_intent_mutable"
        )
        assert (extra["tgenabled"], extra["tgtype"]) == {
            "extra_enabled": ("O", 19),
            "always_enabled": ("A", 19),
            "multi_event": ("O", 23),
        }[case]
    with pytest.raises(RuntimeError, match="legacy shape conflict"), job_db.write() as conn:
        migrate_studio_agent_action_request_keys(conn)

    _assert_legacy_trigger_failure_unchanged(job_db, workspace_id, first, before, case)


@pytest.mark.fresh_schema
def test_action_request_key_migration_normalizes_v112_target_workspace_shape(job_db) -> None:
    workspace_id = _workspace(job_db)
    first, _created = _create(job_db, workspace_id, "legacy-target-workspace")
    with job_db.write() as conn:
        conn.execute("drop table studio_agent_action_request_keys")
        conn.execute(
            "alter table studio_agent_action_requests"
            " rename column workspace_id to target_workspace_id"
        )
        conn.execute(
            "alter table studio_agent_action_requests"
            " rename constraint studio_agent_action_requests_requested_by_workspace_id_kind_key"
            " to studio_agent_action_requests_requested_by_target_workspace__key"
        )
        conn.execute(
            "alter table studio_agent_action_requests"
            " rename constraint studio_agent_action_requests_workspace_id_fkey"
            " to studio_agent_action_requests_target_workspace_id_fkey"
        )
        _replace_legacy_immutable_function(conn)
        conn.execute(
            "create function zz_action_request_noncandidate_permissive()"
            " returns trigger language plpgsql as $$"
            " begin return new; end; $$"
        )
        conn.execute(
            "create trigger zz_action_request_disabled"
            " before update on studio_agent_action_requests for each row"
            " execute function zz_action_request_noncandidate_permissive()"
        )
        conn.execute(
            "alter table studio_agent_action_requests disable trigger zz_action_request_disabled"
        )
        conn.execute(
            "create trigger zz_action_request_after"
            " after update on studio_agent_action_requests for each row"
            " execute function zz_action_request_noncandidate_permissive()"
        )
        conn.execute("delete from schema_migrations where version>=120")

    init_db(job_db.dsn_identity)

    with job_db.read() as conn:
        columns = conn.execute(
            "select column_name from information_schema.columns"
            " where table_schema=current_schema()"
            " and table_name='studio_agent_action_requests'"
        ).fetchall()
        constraints = {
            row["conname"]: row["definition"]
            for row in conn.execute(
                "select conname, pg_get_constraintdef(oid) as definition from pg_constraint"
                " where conrelid='studio_agent_action_requests'::regclass"
            ).fetchall()
        }
        indexes = {
            row["indexname"]: row["indexdef"]
            for row in conn.execute(
                "select indexname, indexdef from pg_indexes"
                " where schemaname=current_schema()"
                " and tablename='studio_agent_action_requests'"
            ).fetchall()
        }
        function = conn.execute(
            "select prosrc from pg_proc where proname='studio_agent_action_request_intent_immutable'"
        ).fetchone()
        triggers = conn.execute(
            "select tgname, tgenabled, tgtype, tgisinternal from pg_trigger"
            " where tgrelid='studio_agent_action_requests'::regclass order by tgname"
        ).fetchall()
        aliases = conn.execute(
            "select idempotency_key, request_id from studio_agent_action_request_keys"
            " where workspace_id=%s order by idempotency_key",
            (workspace_id,),
        ).fetchall()
    column_names = {row["column_name"] for row in columns}
    assert "workspace_id" in column_names
    assert "target_workspace_id" not in column_names
    unique_name = "studio_agent_action_requests_requested_by_workspace_id_kind_key"
    assert unique_name in constraints, constraints
    assert constraints[unique_name] == "UNIQUE (requested_by, workspace_id, kind, idempotency_key)"
    assert constraints["studio_agent_action_requests_workspace_id_fkey"] == (
        "FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE"
    )
    assert "studio_agent_action_requests_requested_by_target_workspace__key" not in constraints
    assert "studio_agent_action_requests_target_workspace_id_fkey" not in constraints
    assert unique_name in indexes
    assert all("target_workspace_id" not in definition for definition in indexes.values())
    assert "new.workspace_id" in function["prosrc"]
    assert "new.target_workspace_id" not in function["prosrc"]
    triggers_by_name = {row["tgname"]: row for row in triggers}
    assert "studio_agent_action_request_intent_immutable" in triggers_by_name
    assert any(row["tgisinternal"] for row in triggers)
    assert triggers_by_name["zz_action_request_disabled"]["tgenabled"] == "D"
    assert triggers_by_name["zz_action_request_after"]["tgtype"] & 19 != 19
    assert [(row["idempotency_key"], row["request_id"]) for row in aliases] == [
        ("legacy-target-workspace", first["id"])
    ]
    assert (
        job_db.get_studio_agent_action_request_by_key(
            "user-1", workspace_id, "run_create", "legacy-target-workspace"
        )["id"]
        == first["id"]
    )
    reused, created = _create(job_db, workspace_id, "legacy-reused")
    assert created is False
    assert reused["id"] == first["id"]
    with job_db.write() as conn:
        ordinary = conn.execute(
            "update studio_agent_action_requests set last_error='ordinary mutable-field update'"
            " where id=%s returning last_error, payload_json",
            (first["id"],),
        ).fetchone()
    assert ordinary == {
        "last_error": "ordinary mutable-field update",
        "payload_json": first["payload_json"],
    }
    with pytest.raises(psycopg.Error, match="intent is immutable"), job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests set payload_json='{}' where id=%s",
            (first["id"],),
        )


@pytest.mark.fresh_schema
def test_action_request_key_migration_rejects_wrong_constraint_identity(job_db) -> None:
    workspace_id = _workspace(job_db)
    first, _created = _create(job_db, workspace_id, "wrong-constraint-identity")
    with job_db.write() as conn:
        conn.execute("drop table studio_agent_action_request_keys")
        conn.execute(
            "alter table studio_agent_action_requests"
            " rename column workspace_id to target_workspace_id"
        )
        conn.execute(
            "alter table studio_agent_action_requests"
            " rename constraint studio_agent_action_requests_workspace_id_fkey"
            " to studio_agent_action_requests_target_workspace_id_fkey"
        )
        conn.execute(
            "alter table studio_agent_action_requests"
            " drop constraint studio_agent_action_requests_requested_by_workspace_id_kind_key"
        )
        conn.execute(
            "alter table studio_agent_action_requests add constraint"
            " studio_agent_action_requests_requested_by_target_workspace__key"
            " unique(requested_by, target_workspace_id, kind)"
        )
        _replace_legacy_immutable_function(conn)
        conn.execute("delete from schema_migrations where version>=120")

    with pytest.raises(RuntimeError, match="legacy shape conflict"):
        init_db(job_db.dsn_identity)

    with job_db.read() as conn:
        columns = conn.execute(
            "select column_name from information_schema.columns"
            " where table_schema=current_schema()"
            " and table_name='studio_agent_action_requests'"
        ).fetchall()
        unique = conn.execute(
            "select pg_get_constraintdef(oid) as definition from pg_constraint"
            " where conrelid='studio_agent_action_requests'::regclass"
            " and conname='studio_agent_action_requests_requested_by_target_workspace__key'"
        ).fetchone()
        table = conn.execute(
            "select to_regclass('studio_agent_action_request_keys') as name"
        ).fetchone()
        migration = conn.execute(
            "select count(*) as n from schema_migrations where version=120"
        ).fetchone()
        request = conn.execute(
            "select payload_hash from studio_agent_action_requests where id=%s",
            (first["id"],),
        ).fetchone()
    column_names = {row["column_name"] for row in columns}
    assert "target_workspace_id" in column_names
    assert "workspace_id" not in column_names
    assert unique["definition"] == "UNIQUE (requested_by, target_workspace_id, kind)"
    assert table["name"] is None
    assert migration["n"] == 0
    assert request["payload_hash"] == first["payload_hash"]


@pytest.mark.fresh_schema
@pytest.mark.parametrize("shape", ["both", "missing"])
def test_action_request_key_migration_rejects_ambiguous_workspace_shapes(
    job_db, shape: str
) -> None:
    workspace_id = _workspace(job_db)
    _create(job_db, workspace_id, "ambiguous-workspace")
    with job_db.write() as conn:
        conn.execute("drop table studio_agent_action_request_keys")
        if shape == "both":
            conn.execute(
                "alter table studio_agent_action_requests add column target_workspace_id text"
            )
        else:
            conn.execute("alter table studio_agent_action_requests drop column workspace_id")
        conn.execute("delete from schema_migrations where version>=120")

    with pytest.raises(RuntimeError, match="workspace identity conflict"):
        init_db(job_db.dsn_identity)

    with job_db.read() as conn:
        table = conn.execute(
            "select to_regclass('studio_agent_action_request_keys') as name"
        ).fetchone()
        migration = conn.execute(
            "select count(*) as n from schema_migrations where version=120"
        ).fetchone()
    assert table["name"] is None
    assert migration["n"] == 0


def test_action_request_key_aliases_cascade_with_the_request(job_db) -> None:
    workspace_id = _workspace(job_db)
    row, _created = _create(job_db, workspace_id, "cascade-key")
    with job_db.write() as conn:
        conn.execute("delete from studio_agent_action_requests where id=%s", (row["id"],))
        aliases = conn.execute(
            "select count(*) as n from studio_agent_action_request_keys where request_id=%s",
            (row["id"],),
        ).fetchone()
    assert aliases["n"] == 0
