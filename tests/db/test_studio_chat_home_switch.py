"""Schema v117/v118 and transactional Home-switch intent coverage."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from server.app.db.schema import init_db
from server.app.db.transaction import read_connection, write_transaction
from server.app.services.job_errors import ForbiddenError, NotFoundError
from tests.helpers.pg_waits import backend_pid, wait_until_blocked_by
from tests.postgres_support import TEST_DATABASE_URL


def _session(job_db, *, status="idle"):
    workspace = job_db.create_workspace(name="Home A", workspace_id="home_a")["id"]
    target = job_db.create_workspace(name="Home B", workspace_id="home_b")["id"]
    user = str(job_db.create_user("home-switch-db", password_hash=None)["id"])
    session_id = job_db.create_studio_chat_session(workspace, user, "fake-agent")
    job_db.update_studio_chat_session(session_id, status=status)
    job_db.upsert_workspace_member(workspace, user, "editor")
    job_db.upsert_workspace_member(target, user, "editor")
    return session_id, workspace, target, user


@pytest.mark.fresh_schema
def test_v116_sessions_upgrade_with_home_and_startup_identity(job_db) -> None:
    session_id, workspace, _target, _user = _session(job_db)
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute("delete from schema_migrations where version >= 117")
        conn.execute("drop table studio_chat_home_switches")
        conn.execute("alter table studio_chat_sessions drop column startup_attempt_id")
        conn.execute("alter table studio_chat_sessions drop column home_workspace_id")
        conn.execute("alter table studio_chat_sessions drop column home_generation")

    init_db(TEST_DATABASE_URL)

    session = job_db.get_studio_chat_session(session_id)
    assert session["workspace_id"] == workspace
    assert session["home_workspace_id"] == workspace
    assert session["home_generation"] == 1
    assert "startup_attempt_id" not in session
    with read_connection(TEST_DATABASE_URL) as conn:
        raw = conn.execute(
            "select startup_attempt_id from studio_chat_sessions where id=%s", (session_id,)
        ).fetchone()
        migrations = conn.execute(
            "select version, name from schema_migrations where version >= 117"
        ).fetchall()
    assert raw["startup_attempt_id"]
    assert {row["version"]: row["name"] for row in migrations} == {
        117: "studio_chat_home_switch",
        118: "studio_chat_startup_attempts",
        119: "studio_agent_node_code_publish",
        120: "studio_agent_action_request_keys",
        121: "job_labels",
        122: "package_share_lifecycle",
        123: "job_label_catalog",
        124: "object_reference_roots",
        125: "artifact_ref_release",
        126: "node_memo_foundation",
        127: "package_physical_lifecycle",
        128: "reporting_candidate_indexes",
        129: "node_memo_events",
    }


def test_home_switch_claim_replay_completion_and_switch_back(job_db) -> None:
    session_id, workspace, target, user = _session(job_db)
    first = job_db.claim_studio_chat_home_switch(
        session_id, workspace, "intent-a-b", target, 1, startup_attempt_id="attempt-a-b"
    )
    assert first["outcome"] == "claimed"
    assert first["generation"] == 2
    assert first["session"]["home_workspace_id"] == workspace
    assert first["session"]["status"] == "starting"
    assert job_db.get_studio_chat_startup_state(session_id)["startup_attempt_id"] == "attempt-a-b"

    replay = job_db.claim_studio_chat_home_switch(session_id, workspace, "intent-a-b", target, 1)
    assert replay["outcome"] == "replay"
    assert replay["session"]["home_generation"] == 1
    assert (
        job_db.claim_studio_chat_home_switch(session_id, workspace, "intent-a-b", workspace, 1)[
            "outcome"
        ]
        == "intent_conflict"
    )
    assert (
        job_db.claim_studio_chat_home_switch(session_id, workspace, "intent-other", target, 1)[
            "outcome"
        ]
        == "busy"
    )

    job_db.update_studio_chat_session(session_id, status="idle", acp_session_id="acp-b")
    completed = job_db.complete_studio_chat_home_switch(
        session_id, "intent-a-b", target, 1, 2, "acp-b", user, "attempt-a-b"
    )
    assert completed["home_workspace_id"] == target
    assert completed["home_generation"] == 2
    assert completed["workspace_id"] == workspace
    assert (
        job_db.complete_studio_chat_home_switch(
            session_id, "intent-a-b", target, 1, 2, "acp-b", user, "attempt-a-b"
        )
        is None
    )

    back = job_db.claim_studio_chat_home_switch(
        session_id, workspace, "intent-b-a", workspace, 2, startup_attempt_id="attempt-b-a"
    )
    assert back["outcome"] == "claimed"
    assert back["generation"] == 3
    assert job_db.get_studio_chat_startup_state(session_id)["startup_attempt_id"] == "attempt-b-a"
    job_db.update_studio_chat_session(session_id, status="idle", acp_session_id="acp-a")
    restored = job_db.complete_studio_chat_home_switch(
        session_id, "intent-b-a", workspace, 2, 3, "acp-a", user, "attempt-b-a"
    )
    assert restored["home_workspace_id"] == workspace
    assert restored["home_generation"] == 3
    assert (
        job_db.complete_studio_chat_home_switch(
            session_id, "intent-a-b", target, 1, 2, "acp-b", user, "attempt-a-b"
        )
        is None
    )
    assert job_db.get_studio_chat_session(session_id)["home_workspace_id"] == workspace
    old_replay = job_db.claim_studio_chat_home_switch(
        session_id, workspace, "intent-a-b", target, 1
    )
    assert old_replay["session"]["home_workspace_id"] == workspace
    assert old_replay["session"]["home_generation"] == 3


def test_concurrent_same_intent_has_one_claim(job_db) -> None:
    session_id, workspace, target, _user = _session(job_db)
    barrier = threading.Barrier(2)

    def claim():
        barrier.wait()
        return job_db.claim_studio_chat_home_switch(
            session_id, workspace, "shared-intent", target, 1
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _index: claim(), range(2)))
    assert sorted(result["outcome"] for result in results) == ["claimed", "replay"]
    current = job_db.get_studio_chat_session(session_id)
    assert current["home_workspace_id"] == workspace
    assert current["home_generation"] == 1
    assert current["status"] == "starting"


def test_same_home_intent_is_a_persistent_noop(job_db) -> None:
    session_id, workspace, _target, _user = _session(job_db, status="running")
    result = job_db.claim_studio_chat_home_switch(
        session_id, workspace, "already-home", workspace, 1
    )
    assert result["outcome"] == "noop"
    assert result["session"]["status"] == "running"
    assert result["session"]["home_generation"] == 1
    intent = job_db.get_studio_chat_home_switch(session_id, "already-home")
    assert intent["status"] == "applied"
    assert intent["generation"] == 1


@pytest.mark.parametrize(
    ("revocation", "error_type"),
    [("viewer", ForbiddenError), ("non-member", NotFoundError), ("deleted", NotFoundError)],
)
def test_ready_commit_rechecks_target_role(job_db, revocation, error_type) -> None:
    session_id, workspace, target, user = _session(job_db)
    job_db.claim_studio_chat_home_switch(
        session_id,
        workspace,
        "revoked",
        target,
        1,
        startup_attempt_id=f"attempt-{revocation}",
    )
    job_db.update_studio_chat_session(session_id, status="idle", acp_session_id="acp-b")
    if revocation == "viewer":
        job_db.upsert_workspace_member(target, user, "viewer")
    elif revocation == "non-member":
        job_db.delete_workspace_member(target, user)
    else:
        job_db.delete_workspace(target)

    with pytest.raises(error_type):
        job_db.complete_studio_chat_home_switch(
            session_id, "revoked", target, 1, 2, "acp-b", user, f"attempt-{revocation}"
        )

    current = job_db.get_studio_chat_session(session_id)
    assert current["home_workspace_id"] == workspace
    assert current["home_generation"] == 1
    assert current["status"] == "error"
    assert job_db.get_studio_chat_home_switch(session_id, "revoked")["status"] == "failed"


def test_ready_commit_waits_for_inflight_revocation_and_observes_it(job_db) -> None:
    session_id, workspace, target, user = _session(job_db)
    job_db.claim_studio_chat_home_switch(
        session_id,
        workspace,
        "locked-revoke",
        target,
        1,
        startup_attempt_id="attempt-locked-revoke",
    )
    job_db.update_studio_chat_session(session_id, status="idle", acp_session_id="acp-b")
    outcome: dict[str, object] = {}

    def complete() -> None:
        try:
            outcome["result"] = job_db.complete_studio_chat_home_switch(
                session_id, "locked-revoke", target, 1, 2, "acp-b", user, "attempt-locked-revoke"
            )
        except Exception as exc:  # noqa: BLE001 - asserted in the main thread
            outcome["error"] = exc

    thread = threading.Thread(target=complete)
    try:
        with job_db.write() as revocation:
            revocation.execute(
                "update workspace_members set role='viewer' where workspace_id=%s and user_id=%s",
                (target, user),
            )
            thread.start()
            wait_until_blocked_by(backend_pid(revocation), thread=thread)
    finally:
        thread.join(timeout=30)
    assert not thread.is_alive()
    assert isinstance(outcome.get("error"), ForbiddenError)
    assert outcome.get("result") is None
    current = job_db.get_studio_chat_session(session_id)
    assert current["home_workspace_id"] == workspace
    assert current["home_generation"] == 1
    assert current["status"] == "error"
    assert job_db.get_studio_chat_home_switch(session_id, "locked-revoke")["status"] == "failed"


def test_failed_claim_race_is_distinct_and_new_intent_can_claim(job_db) -> None:
    session_id, workspace, target, _user = _session(job_db)
    first = job_db.claim_studio_chat_home_switch(
        session_id,
        workspace,
        "failed-race",
        target,
        1,
        startup_attempt_id="attempt-failed-race",
    )
    assert first["outcome"] == "claimed"
    assert job_db.fail_studio_chat_home_switch(
        session_id, "failed-race", workspace, 1, "attempt-failed-race"
    )

    raced = job_db.claim_studio_chat_home_switch(session_id, workspace, "failed-race", target, 1)
    assert raced["outcome"] == "intent_failed"

    job_db.update_studio_chat_session(session_id, status="idle")
    replacement = job_db.claim_studio_chat_home_switch(
        session_id,
        workspace,
        "replacement-intent",
        target,
        1,
        startup_attempt_id="attempt-replacement",
    )
    assert replacement["outcome"] == "claimed"
    assert replacement["generation"] == 2
