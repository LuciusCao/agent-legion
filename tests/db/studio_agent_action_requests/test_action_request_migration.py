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
