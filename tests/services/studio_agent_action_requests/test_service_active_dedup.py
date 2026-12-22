"""Service-level active dedup keeps scoped responses and exact-key conflicts safe."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier, Event, get_ident

import pytest
from pydantic import TypeAdapter

from server.app.jobs.queries.workspace_release_manifests import release_manifest_hash
from server.app.routes.studio_agent_action_request_contracts import (
    StudioAgentAction,
    StudioAgentActionRequestCreate,
)
from server.app.services.job_errors import ConflictError, NotFoundError
from server.app.services.studio_agent_action_requests import (
    StudioAgentActionRequestForbiddenError,
    StudioAgentActionRequestsService,
)

_TARGET = "service-active-dedup"


def _action(names: list[str] | None = None) -> dict:
    return {
        "kind": "release_manifest_update",
        "artifact_names": names or ["result.json"],
        "expected_revision": 0,
        "expected_manifest_hash": release_manifest_hash([]),
    }


def _payload(action: dict, key: str) -> StudioAgentActionRequestCreate:
    return StudioAgentActionRequestCreate.model_validate({"action": action, "idempotency_key": key})


@pytest.fixture
def service_context(job_db, settings):
    job_db.create_workspace(_TARGET, workspace_id=_TARGET)
    user = dict(job_db.create_user("service-dedup-admin", password_hash=None, role="admin"))
    service = StudioAgentActionRequestsService(
        job_db,
        None,
        None,
        None,
        TypeAdapter(StudioAgentAction).validate_python,
        settings,
    )
    return service, job_db, user


def _assert_single_canonical(job_db, request_id: str, key: str) -> None:
    with job_db.read() as conn:
        request_count = conn.execute(
            "select count(*) as n from studio_agent_action_requests"
        ).fetchone()["n"]
        aliases = conn.execute(
            "select idempotency_key, request_id from studio_agent_action_request_keys"
        ).fetchall()
    assert request_count == 1
    assert [(row["idempotency_key"], row["request_id"]) for row in aliases] == [(key, request_id)]


def test_confirming_reuse_returns_existing_version_without_scoped_confirmation_key(
    service_context,
) -> None:
    service, job_db, user = service_context
    action = _action()
    first = service.create(_TARGET, _payload(action, "first"), user)
    outcome, claimed = job_db.claim_studio_agent_action_request(
        first["id"],
        payload_hash=first["payload_hash"],
        expected_version=first["version"],
        confirmation_key="private-confirmation-key",
        confirmer_id=str(user["id"]),
        claim_token="private-claim-token",
    )
    assert outcome == "claimed"
    assert claimed is not None

    reused = service.create(_TARGET, _payload(action, "second"), user)

    assert reused["id"] == first["id"]
    assert reused["status"] == "confirming"
    assert reused["version"] == claimed["version"]
    assert reused["confirmation_key"] is None
    with job_db.read() as conn:
        assert (
            conn.execute("select count(*) as n from studio_agent_action_requests").fetchone()["n"]
            == 1
        )


def test_transaction_exact_key_hash_mismatch_still_conflicts_when_active_payload_exists(
    service_context, monkeypatch
) -> None:
    service, job_db, user = service_context
    exact = service.create(_TARGET, _payload(_action(["exact.json"]), "exact"), user)
    active = service.create(_TARGET, _payload(_action(), "active"), user)
    monkeypatch.setattr(
        job_db,
        "get_studio_agent_action_request_by_key",
        lambda *args: None,
    )

    with pytest.raises(ConflictError, match="idempotency_key"):
        service.create(_TARGET, _payload(_action(), "exact"), user)

    assert job_db.get_studio_agent_action_request(exact["id"])["status"] == "pending"
    assert job_db.get_studio_agent_action_request(active["id"])["status"] == "pending"


def test_reused_key_keeps_its_payload_binding_for_later_conflicts(service_context) -> None:
    service, _job_db, user = service_context
    action = _action()
    first = service.create(_TARGET, _payload(action, "canonical-key"), user)
    reused = service.create(_TARGET, _payload(action, "reused-key"), user)
    assert reused["id"] == first["id"]

    with pytest.raises(ConflictError, match="idempotency_key"):
        service.create(_TARGET, _payload(_action(["different.json"]), "reused-key"), user)


@pytest.mark.parametrize("terminal_status", ["cancelled", "expired", "confirmed"])
def test_reused_key_replays_the_canonical_request_after_terminal_status(
    service_context, terminal_status: str
) -> None:
    service, job_db, user = service_context
    action = _action()
    first = service.create(_TARGET, _payload(action, "canonical-key"), user)
    reused = service.create(_TARGET, _payload(action, "reused-key"), user)
    assert reused["id"] == first["id"]
    if terminal_status == "cancelled":
        terminal = job_db.cancel_studio_agent_action_request(
            first["id"],
            payload_hash=first["payload_hash"],
            expected_version=first["version"],
        )
    elif terminal_status == "expired":
        with job_db.write() as conn:
            terminal = conn.execute(
                "update studio_agent_action_requests set status='expired',"
                " version=version+1, resolved_at=current_timestamp where id=%s"
                " returning id",
                (first["id"],),
            ).fetchone()
    else:
        outcome, claimed = job_db.claim_studio_agent_action_request(
            first["id"],
            payload_hash=first["payload_hash"],
            expected_version=first["version"],
            confirmation_key="confirmation-key",
            confirmer_id=str(user["id"]),
            claim_token="claim-key",
        )
        assert outcome == "claimed"
        assert claimed is not None
        terminal = job_db.resolve_studio_agent_action_request(first["id"], "claim-key", {})
    assert terminal is not None

    replayed = service.create(_TARGET, _payload(action, "reused-key"), user)

    assert replayed["id"] == first["id"]
    assert replayed["status"] == terminal_status


def test_reused_key_replay_rechecks_workspace_authorization(service_context) -> None:
    service, job_db, _admin = service_context
    member = dict(job_db.create_user("service-dedup-member", password_hash=None, role="member"))
    job_db.upsert_workspace_member(_TARGET, str(member["id"]), "editor")
    action = _action()
    first = service.create(_TARGET, _payload(action, "canonical-key"), member)
    reused = service.create(_TARGET, _payload(action, "reused-key"), member)
    assert reused["id"] == first["id"]

    job_db.upsert_workspace_member(_TARGET, str(member["id"]), "viewer")
    with pytest.raises(StudioAgentActionRequestForbiddenError):
        service.create(_TARGET, _payload(action, "reused-key"), member)
    job_db.delete_workspace_member(_TARGET, str(member["id"]))
    with pytest.raises(NotFoundError, match="Workspace not found"):
        service.create(_TARGET, _payload(action, "reused-key"), member)

    job_db.upsert_workspace_member(_TARGET, str(member["id"]), "editor")
    restored = service.create(_TARGET, _payload(action, "reused-key"), member)
    assert restored["id"] == first["id"]


@pytest.mark.parametrize("commit_point", ["between_key_reads", "after_key_reads"])
def test_exact_key_create_race_uses_consistent_identity_snapshot(
    service_context, monkeypatch, commit_point: str
) -> None:
    service, job_db, user = service_context
    original_write = job_db.write
    reader_paused = Event()
    release_reader = Event()
    reader_ident = None
    did_pause = False

    @contextmanager
    def controlled_write():
        with original_write() as conn:

            class ControlledConnection:
                def execute(self, query, params=None):
                    nonlocal did_pause
                    cursor = conn.execute(query, params)
                    marker = (
                        "select request_id from studio_agent_action_request_keys"
                        if commit_point == "between_key_reads"
                        else "select id from studio_agent_action_requests"
                    )
                    if get_ident() == reader_ident and not did_pause and marker in query:
                        did_pause = True
                        reader_paused.set()
                        assert release_reader.wait(timeout=10)
                    return cursor

            yield ControlledConnection()

    monkeypatch.setattr(job_db, "write", controlled_write)

    def reader_create():
        nonlocal reader_ident
        reader_ident = get_ident()
        return service.create(_TARGET, _payload(_action(), "snapshot-race"), user)

    with ThreadPoolExecutor(max_workers=1) as pool:
        reader = pool.submit(reader_create)
        try:
            assert reader_paused.wait(timeout=10)
            canonical = service.create(_TARGET, _payload(_action(), "snapshot-race"), user)
        finally:
            release_reader.set()
        replay = reader.result(timeout=10)

    assert replay["id"] == canonical["id"]
    _assert_single_canonical(job_db, canonical["id"], "snapshot-race")


def test_concurrent_same_key_same_payload_replays_without_false_conflict(service_context) -> None:
    service, job_db, user = service_context
    start = Barrier(3)

    def create():
        start.wait(timeout=10)
        return service.create(_TARGET, _payload(_action(), "same-key"), user)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(create)
        second = pool.submit(create)
        start.wait(timeout=10)
        first_row = first.result(timeout=10)
        second_row = second.result(timeout=10)

    assert first_row["id"] == second_row["id"]
    _assert_single_canonical(job_db, first_row["id"], "same-key")
