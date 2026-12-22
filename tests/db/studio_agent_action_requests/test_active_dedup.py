"""Active payload deduplication preserves exact-key and lease semantics."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier

import pytest

from server.app.services.job_errors import ConflictError

_PAYLOAD_HASH = "a" * 64
_OTHER_HASH = "b" * 64
_KIND = "release_manifest_update"


def _workspace(job_db) -> str:
    return str(job_db.create_workspace("action-request-active-dedup")["id"])


def _create(
    job_db,
    workspace_id: str,
    key: str,
    *,
    payload_hash: str = _PAYLOAD_HASH,
    ttl_seconds: int = 3600,
):
    return job_db.create_studio_agent_action_request(
        target_workspace_id=workspace_id,
        kind=_KIND,
        requested_by="user-1",
        idempotency_key=key,
        payload_json=json.dumps({"kind": _KIND}, separators=(",", ":")),
        payload_hash=payload_hash,
        ttl_seconds=ttl_seconds,
    )


def _insert_historical(
    job_db,
    workspace_id: str,
    key: str,
    *,
    status: str = "pending",
    payload_hash: str = _PAYLOAD_HASH,
    created_offset: int = -20,
    expires_offset: int = 3600,
) -> str:
    request_id = f"request-{key}"
    with job_db.write() as conn:
        conn.execute(
            "insert into studio_agent_action_requests("
            "id, workspace_id, kind, requested_by, idempotency_key, payload_json,"
            " payload_hash, status, version, created_at, expires_at) values"
            " (%s, %s, %s, 'user-1', %s, %s, %s, %s, 1,"
            " current_timestamp + (%s * interval '1 second'),"
            " current_timestamp + (%s * interval '1 second'))",
            (
                request_id,
                workspace_id,
                _KIND,
                key,
                json.dumps({"kind": _KIND}, separators=(",", ":")),
                payload_hash,
                status,
                created_offset,
                expires_offset,
            ),
        )
        conn.execute(
            "insert into studio_agent_action_request_keys("
            "requested_by, workspace_id, kind, idempotency_key, request_id, created_at)"
            " values ('user-1', %s, %s, %s, %s,"
            " current_timestamp + (%s * interval '1 second'))",
            (workspace_id, _KIND, key, request_id, created_offset),
        )
    return request_id


def _statuses(job_db) -> dict[str, str]:
    with job_db.read() as conn:
        rows = conn.execute(
            "select id, status from studio_agent_action_requests order by id"
        ).fetchall()
    return {str(row["id"]): str(row["status"]) for row in rows}


def test_concurrent_different_keys_same_payload_create_only_one_active_request(job_db) -> None:
    workspace_id = _workspace(job_db)
    start = Barrier(3)

    def create(key: str):
        start.wait(timeout=10)
        return _create(job_db, workspace_id, key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(create, "concurrent-a")
        second = pool.submit(create, "concurrent-b")
        start.wait(timeout=10)
        first_row, first_created = first.result(timeout=10)
        second_row, second_created = second.result(timeout=10)

    assert first_row["id"] == second_row["id"]
    assert sorted((first_created, second_created)) == [False, True]
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from studio_agent_action_requests"
                " where status in ('pending', 'confirming')"
            ).fetchone()["n"]
            == 1
        )
        aliases = conn.execute(
            "select idempotency_key, request_id from studio_agent_action_request_keys"
            " where requested_by='user-1' and workspace_id=%s and kind=%s"
            " order by idempotency_key",
            (workspace_id, _KIND),
        ).fetchall()
    assert [(row["idempotency_key"], row["request_id"]) for row in aliases] == [
        ("concurrent-a", first_row["id"]),
        ("concurrent-b", first_row["id"]),
    ]


def test_create_advisory_lock_covers_different_idempotency_keys(job_db, monkeypatch) -> None:
    workspace_id = _workspace(job_db)
    original_write = job_db.write
    lock_identities: list[list[str]] = []

    @contextmanager
    def recording_write():
        with original_write() as conn:

            class RecordingConnection:
                def execute(self, query, params=None):
                    if "pg_advisory_xact_lock" in query and "studio-agent-action-request:" in query:
                        lock_identities.append(json.loads(params[0]))
                    return conn.execute(query, params)

            yield RecordingConnection()

    monkeypatch.setattr(job_db, "write", recording_write)

    _create(job_db, workspace_id, "lock-observation")

    assert lock_identities == [["user-1", workspace_id, _KIND]]


def test_different_key_reuses_confirming_request_without_taking_its_lease(job_db) -> None:
    workspace_id = _workspace(job_db)
    row, created = _create(job_db, workspace_id, "original")
    assert created
    outcome, claimed = job_db.claim_studio_agent_action_request(
        row["id"],
        payload_hash=row["payload_hash"],
        expected_version=row["version"],
        confirmation_key="confirmation-original",
        confirmer_id="user-1",
        claim_token="claim-original",
    )
    assert outcome == "claimed"
    assert claimed is not None

    reused, reused_created = _create(job_db, workspace_id, "different-key")

    assert reused_created is False
    assert reused["id"] == row["id"]
    assert reused["status"] == "confirming"
    for field in (
        "version",
        "confirmed_by",
        "confirmation_key",
        "claim_token",
        "claimed_at",
        "claim_expires_at",
    ):
        assert reused[field] == claimed[field]
    assert job_db.heartbeat_studio_agent_action_request(row["id"], "claim-original") is True


@pytest.mark.parametrize("terminal_status", ["cancelled", "expired", "confirmed"])
def test_exact_key_terminal_replay_is_not_shadowed_by_another_active_request(
    job_db, terminal_status: str
) -> None:
    workspace_id = _workspace(job_db)
    exact_id = _insert_historical(
        job_db, workspace_id, "exact", status=terminal_status, created_offset=-30
    )
    _insert_historical(job_db, workspace_id, "active", created_offset=-20)

    replayed, created = _create(job_db, workspace_id, "exact")

    assert created is False
    assert replayed["id"] == exact_id
    assert replayed["status"] == terminal_status


def test_exact_key_row_wins_before_active_payload_reuse(job_db) -> None:
    workspace_id = _workspace(job_db)
    exact_id = _insert_historical(
        job_db, workspace_id, "exact", payload_hash=_OTHER_HASH, created_offset=-30
    )
    _insert_historical(job_db, workspace_id, "active", created_offset=-20)

    exact, created = _create(job_db, workspace_id, "exact")

    assert created is False
    assert exact["id"] == exact_id
    assert exact["payload_hash"] == _OTHER_HASH


def test_latest_expired_row_does_not_hide_an_older_active_request(job_db) -> None:
    workspace_id = _workspace(job_db)
    active_id = _insert_historical(
        job_db, workspace_id, "active", created_offset=-30, expires_offset=3600
    )
    expired_id = _insert_historical(
        job_db, workspace_id, "latest-expired", created_offset=-10, expires_offset=-1
    )

    reused, created = _create(job_db, workspace_id, "new-key")

    assert created is False
    assert reused["id"] == active_id
    assert reused["status"] == "pending"
    assert _statuses(job_db)[active_id] == "pending"
    assert job_db.get_studio_agent_action_request(expired_id)["status"] == "expired"


def test_expired_payload_can_be_created_under_a_different_key(job_db) -> None:
    workspace_id = _workspace(job_db)
    expired, created = _create(job_db, workspace_id, "expired", ttl_seconds=-1)
    assert created

    replacement, replacement_created = _create(job_db, workspace_id, "replacement")

    assert replacement_created is True
    assert replacement["id"] != expired["id"]
    assert replacement["status"] == "pending"
    assert job_db.get_studio_agent_action_request(expired["id"])["status"] == "expired"


def test_reusing_historical_duplicates_does_not_clean_or_transition_them(job_db) -> None:
    workspace_id = _workspace(job_db)
    pending_id = _insert_historical(job_db, workspace_id, "historic-pending", created_offset=-40)
    confirming_id = _insert_historical(
        job_db, workspace_id, "historic-confirming", status="confirming", created_offset=-30
    )
    before = _statuses(job_db)

    reused, created = _create(job_db, workspace_id, "new-key")

    assert created is False
    assert reused["id"] in {pending_id, confirming_id}
    assert _statuses(job_db) == before


def test_alias_and_original_key_disagreement_fails_closed(job_db) -> None:
    workspace_id = _workspace(job_db)
    first, _created = _create(job_db, workspace_id, "canonical-key")
    reused, reused_created = _create(job_db, workspace_id, "reused-key")
    assert reused_created is False
    assert reused["id"] == first["id"]
    with job_db.write() as conn:
        conn.execute(
            "insert into studio_agent_action_requests("
            "id, workspace_id, kind, requested_by, idempotency_key, payload_json,"
            " payload_hash, status, version, expires_at) values"
            " ('conflicting-original', %s, %s, 'user-1', 'reused-key', %s, %s,"
            " 'pending', 1, current_timestamp + interval '1 hour')",
            (
                workspace_id,
                _KIND,
                json.dumps({"kind": _KIND}, separators=(",", ":")),
                _OTHER_HASH,
            ),
        )

    with pytest.raises(ConflictError, match="binding"):
        _create(job_db, workspace_id, "reused-key")


def test_original_key_without_its_alias_fails_closed(job_db) -> None:
    workspace_id = _workspace(job_db)
    first, _created = _create(job_db, workspace_id, "canonical-key")
    with job_db.write() as conn:
        conn.execute(
            "delete from studio_agent_action_request_keys where request_id=%s",
            (first["id"],),
        )

    with pytest.raises(ConflictError, match="binding"):
        job_db.get_studio_agent_action_request_by_key(
            "user-1", workspace_id, _KIND, "canonical-key"
        )
