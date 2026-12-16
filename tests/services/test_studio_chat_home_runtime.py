"""Real ACP Home migration: context, idempotency, retirement and recovery."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from server.app.auth.scoped_tokens import authenticate_scoped_token
from server.app.auth.sessions import hash_token
from server.app.services.job_errors import ConflictError, InvalidOperationError
from server.app.services.studio_chat_context import build_session_context
from server.app.studio_chat import home_switch, spawn
from server.app.studio_chat.resume_context import RESUME_TRANSCRIPT_HEADER
from tests.helpers import studio_chat_fixtures, wait_for_predicate

chat = studio_chat_fixtures.chat
LOAD_SCRIPT = studio_chat_fixtures.LOAD_SCRIPT


def _wait_idle(service, session_id: str) -> None:
    wait_for_predicate(
        lambda: service.get_session(session_id)["status"] == "idle", timeout=20, interval=0.05
    )


def _user(user_id: str) -> dict:
    return {"id": user_id, "role": "member"}


def _target(job_db, workspace_id: str, user_id: str, name: str = "Home B") -> str:
    target = job_db.create_workspace(name=name, workspace_id=workspace_id)["id"]
    job_db.upsert_workspace_member(workspace_id, user_id, "editor")
    return target


def _read_sink(script_path: Path) -> list[dict]:
    path = Path(str(script_path) + ".sink.jsonl")
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_switch_round_trip_preserves_history_and_fences_old_runtime(chat, job_db) -> None:
    service, _bus, register, workspace, user_id = chat
    job_db.upsert_workspace_member(workspace, user_id, "editor")
    target = _target(job_db, "home_b", user_id)
    script_path = register(LOAD_SCRIPT)
    session = service.create_session(workspace, user_id, "fake-agent")
    session_id = session["id"]
    service.set_selected_node(session_id, workspace, "origin-node")
    service.set_draft_yaml(session_id, workspace, "origin: draft")
    service.send_message(session_id, workspace, "history before switch")
    _wait_idle(service, session_id)
    old_runtime = service.runtime(session_id)
    old_callbacks = old_runtime.handle.callbacks

    switched = service.switch_home(session_id, workspace, _user(user_id), target, 1, "switch-a-b")
    assert switched["workspace_id"] == workspace
    assert switched["home_workspace_id"] == target
    assert switched["home_generation"] == 2
    assert switched["status"] == "idle"
    new_runtime = service.runtime(session_id)
    assert new_runtime is not old_runtime
    assert new_runtime.home_generation == 2
    assert old_runtime.closed
    assert job_db.get_scoped_token_user(hash_token(old_runtime.token)) is None
    new_identity = authenticate_scoped_token(job_db, new_runtime.token)
    assert new_identity["scoped_workspace_id"] == target
    context = build_session_context(job_db, session_id, new_identity)
    assert context["workspace_id"] == target
    assert context["selected_node_key"] is None
    assert context["draft_yaml"] is None

    before = len(service.list_messages(session_id, workspace))
    old_callbacks.on_update(
        {"sessionUpdate": "agent_message_chunk", "content": {"text": "late old text"}}
    )
    old_callbacks.on_error("late old failure", fatal=True)
    assert len(service.list_messages(session_id, workspace)) == before
    assert service.get_session(session_id)["status"] == "idle"

    replay = service.switch_home(session_id, workspace, _user(user_id), target, 1, "switch-a-b")
    assert replay["home_generation"] == 2
    assert service.runtime(session_id) is new_runtime
    service.send_message(session_id, workspace, "create in B")
    _wait_idle(service, session_id)

    restored = service.switch_home(
        session_id, workspace, _user(user_id), workspace, 2, "switch-b-a"
    )
    assert restored["home_workspace_id"] == workspace
    assert restored["home_generation"] == 3
    assert service.runtime(session_id) is not new_runtime
    old_replay = service.switch_home(session_id, workspace, _user(user_id), target, 1, "switch-a-b")
    assert old_replay["home_workspace_id"] == workspace
    assert old_replay["home_generation"] == 3
    restored_identity = authenticate_scoped_token(job_db, service.runtime(session_id).token)
    restored_context = build_session_context(job_db, session_id, restored_identity)
    assert restored_context["selected_node_key"] == "origin-node"
    assert restored_context["draft_yaml"] == "origin: draft"
    texts = [
        row["content"]["text"]
        for row in service.list_messages(session_id, workspace)
        if row["kind"] == "text" and row["role"] == "user"
    ]
    assert texts == ["history before switch", "create in B"]
    sink = _read_sink(script_path)
    loads = [
        entry["received"]
        for entry in sink
        if entry.get("received", {}).get("method") == "session/load"
    ]
    assert [entry["params"]["sessionId"] for entry in loads] == [
        "fake-session-1",
        "fake-session-1",
    ]


def test_busy_or_stale_switch_has_no_side_effect(chat, job_db) -> None:
    service, _bus, register, workspace, user_id = chat
    job_db.upsert_workspace_member(workspace, user_id, "editor")
    target = _target(job_db, "home_b", user_id)
    register(studio_chat_fixtures.TEXT_SCRIPT)
    session = service.create_session(workspace, user_id, "fake-agent")
    runtime = service.runtime(session["id"])
    job_db.update_studio_chat_session(session["id"], status="running")
    with pytest.raises(ConflictError, match="busy"):
        service.switch_home(session["id"], workspace, _user(user_id), target, 1, "busy-switch")
    job_db.update_studio_chat_session(session["id"], status="idle")
    with pytest.raises(ConflictError, match="reload"):
        service.switch_home(session["id"], workspace, _user(user_id), target, 2, "stale-switch")
    current = service.get_session(session["id"])
    assert current["home_workspace_id"] == workspace
    assert current["home_generation"] == 1
    assert service.runtime(session["id"]) is runtime
    assert job_db.get_studio_chat_home_switch(session["id"], "busy-switch") is None


def test_live_turn_cannot_switch_home(chat, job_db) -> None:
    service, _bus, register, workspace, user_id = chat
    job_db.upsert_workspace_member(workspace, user_id, "editor")
    target = _target(job_db, "home_b", user_id)
    register({"on_prompt": [], "wait_for_cancel": True})
    session = service.create_session(workspace, user_id, "fake-agent")
    runtime = service.runtime(session["id"])
    service.send_message(session["id"], workspace, "hold this turn")
    wait_for_predicate(
        lambda: service.get_session(session["id"])["status"] == "running",
        timeout=20,
        interval=0.05,
    )
    with pytest.raises(ConflictError, match="runtime work"):
        service.switch_home(session["id"], workspace, _user(user_id), target, 1, "running-switch")
    current = service.get_session(session["id"])
    assert current["status"] == "running"
    assert current["home_workspace_id"] == workspace
    assert service.runtime(session["id"]) is runtime
    service.cancel(session["id"], workspace)
    _wait_idle(service, session["id"])


def test_idle_row_with_runtime_work_is_still_not_switchable(chat, job_db) -> None:
    service, _bus, register, workspace, user_id = chat
    job_db.upsert_workspace_member(workspace, user_id, "editor")
    target = _target(job_db, "home_b", user_id)
    register(studio_chat_fixtures.TEXT_SCRIPT)
    session = service.create_session(workspace, user_id, "fake-agent")
    runtime = service.runtime(session["id"])
    markers = ("turn_open", "compacting", "inbound_pending", "unprompted_gate")
    for index, marker in enumerate(markers):
        if marker == "unprompted_gate":
            runtime.unprompted_gate = SimpleNamespace(
                open={"turn-1"}, held=[], step_lock=threading.RLock(), step=lambda: None
            )
        else:
            setattr(runtime, marker, 1 if marker == "inbound_pending" else True)
        with pytest.raises(ConflictError, match="runtime work"):
            service.switch_home(
                session["id"], workspace, _user(user_id), target, 1, f"work-{index}"
            )
        assert service.get_session(session["id"])["home_generation"] == 1
        assert service.runtime(session["id"]) is runtime
        if marker == "unprompted_gate":
            runtime.unprompted_gate = None
        else:
            setattr(runtime, marker, 0 if marker == "inbound_pending" else False)


def test_failed_switch_keeps_old_home_and_resume_enables_new_intent(
    chat, job_db, monkeypatch
) -> None:
    service, _bus, register, workspace, user_id = chat
    job_db.upsert_workspace_member(workspace, user_id, "editor")
    target = _target(job_db, "home_b", user_id)
    register(LOAD_SCRIPT)
    session = service.create_session(workspace, user_id, "fake-agent")

    original_spawn = home_switch.spawn_session_runtime

    def fail_spawn(*args, **kwargs):
        raise RuntimeError("injected spawn failure")

    monkeypatch.setattr(home_switch, "spawn_session_runtime", fail_spawn)
    with pytest.raises(RuntimeError, match="injected"):
        service.switch_home(session["id"], workspace, _user(user_id), target, 1, "failed-switch")
    failed = service.get_session(session["id"])
    assert failed["status"] == "error"
    assert failed["home_workspace_id"] == workspace
    assert failed["home_generation"] == 1
    assert service.runtime(session["id"]) is None
    intent = job_db.get_studio_chat_home_switch(session["id"], "failed-switch")
    assert intent["status"] == "failed"
    replay = service.switch_home(
        session["id"], workspace, _user(user_id), target, 1, "failed-switch"
    )
    assert replay["status"] == "error"
    assert replay["home_workspace_id"] == workspace

    monkeypatch.setattr(home_switch, "spawn_session_runtime", original_spawn)
    resumed = service.resume_session(session["id"], workspace, user_id)
    assert resumed["status"] == "idle"
    assert resumed["home_workspace_id"] == workspace
    switched = service.switch_home(
        session["id"], workspace, _user(user_id), target, 1, "retry-switch"
    )
    assert switched["home_workspace_id"] == target
    assert switched["home_generation"] == 2


def test_late_failure_after_apply_cannot_damage_a_newer_switch(chat, job_db, monkeypatch) -> None:
    service, _bus, register, workspace, user_id = chat
    job_db.upsert_workspace_member(workspace, user_id, "editor")
    target_b = _target(job_db, "home_b", user_id)
    target_c = _target(job_db, "home_c", user_id, "Home C")
    register(studio_chat_fixtures.TEXT_SCRIPT)
    session = service.create_session(workspace, user_id, "fake-agent")
    session_id = session["id"]

    first_spawn_at_warning = threading.Event()
    release_first_spawn = threading.Event()
    delay_enabled = threading.Event()
    first_thread: list[threading.Thread] = []

    def delayed_warning(*args, **kwargs):
        if delay_enabled.is_set() and threading.current_thread() is first_thread[0]:
            first_spawn_at_warning.set()
            assert release_first_spawn.wait(timeout=30)
            raise RuntimeError("late failure from the first switch")

    monkeypatch.setattr(spawn, "warn_callback_unreachable", delayed_warning)
    delay_enabled.set()
    errors: list[Exception] = []

    def first_switch() -> None:
        try:
            service.switch_home(session_id, workspace, _user(user_id), target_b, 1, "late-a-b")
        except Exception as exc:  # noqa: BLE001 - asserted in the main thread
            errors.append(exc)

    thread = threading.Thread(target=first_switch)
    first_thread.append(thread)
    thread.start()
    try:
        assert first_spawn_at_warning.wait(timeout=20)
        applied = service.get_session(session_id)
        assert (applied["home_workspace_id"], applied["home_generation"]) == (target_b, 2)

        second = service.switch_home(
            session_id, workspace, _user(user_id), target_c, 2, "later-b-c"
        )
        assert second["home_workspace_id"] == target_c
        assert second["home_generation"] == 3
        second_runtime = service.runtime(session_id)
    finally:
        release_first_spawn.set()
        thread.join(timeout=30)
    assert not thread.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], RuntimeError)

    current = service.get_session(session_id)
    assert current["home_workspace_id"] == target_c
    assert current["home_generation"] == 3
    assert current["status"] == "idle"
    assert service.runtime(session_id) is second_runtime
    assert not second_runtime.closed
    assert job_db.get_studio_chat_home_switch(session_id, "late-a-b")["status"] == "applied"
    assert job_db.get_studio_chat_home_switch(session_id, "later-b-c")["status"] == "applied"
    service.send_message(session_id, workspace, "C is still usable")
    _wait_idle(service, session_id)


@pytest.mark.parametrize("same_intent", [True, False])
def test_concurrent_loser_cannot_fail_the_claim_winner(
    chat, job_db, monkeypatch, same_intent
) -> None:
    service, _bus, register, workspace, user_id = chat
    job_db.upsert_workspace_member(workspace, user_id, "editor")
    target = _target(job_db, "home_b", user_id)
    register(studio_chat_fixtures.TEXT_SCRIPT)
    session = service.create_session(workspace, user_id, "fake-agent")
    session_id = session["id"]

    both_hold_old_runtime = threading.Barrier(2)
    teardown_started = threading.Event()
    release_teardown = threading.Event()
    loser_done = threading.Event()
    errors: list[Exception] = []

    def synchronized_refresh(runtime) -> None:
        both_hold_old_runtime.wait(timeout=30)

    original_teardown = service.teardown_runtime

    def paused_teardown(*args, **kwargs):
        if not teardown_started.is_set():
            teardown_started.set()
            assert release_teardown.wait(timeout=30)
        return original_teardown(*args, **kwargs)

    monkeypatch.setattr(home_switch, "refresh", synchronized_refresh)
    monkeypatch.setattr(service, "teardown_runtime", paused_teardown)

    def run_switch() -> None:
        intent = "shared-claim" if same_intent else f"intent-{threading.current_thread().name}"
        try:
            service.switch_home(session_id, workspace, _user(user_id), target, 1, intent)
        except Exception as exc:  # noqa: BLE001 - asserted in the main thread
            errors.append(exc)
            loser_done.set()

    threads = [threading.Thread(target=run_switch, name=name) for name in ("first", "second")]
    for thread in threads:
        thread.start()
    try:
        assert teardown_started.wait(timeout=20)
        assert loser_done.wait(timeout=20)
        current = service.get_session(session_id)
        assert current["status"] == "starting"
        if same_intent:
            intent = job_db.get_studio_chat_home_switch(session_id, "shared-claim")
            assert intent["status"] == "switching"
    finally:
        release_teardown.set()
        for thread in threads:
            thread.join(timeout=30)
    assert all(not thread.is_alive() for thread in threads)
    assert len(errors) == 1
    assert isinstance(errors[0], ConflictError)
    assert "runtime changed" in str(errors[0])
    current = service.get_session(session_id)
    assert current["status"] == "idle"
    assert current["home_workspace_id"] == target
    assert current["home_generation"] == 2


def test_first_prompt_after_ready_before_spawn_return_receives_transcript(
    chat, job_db, monkeypatch
) -> None:
    service, _bus, register, workspace, user_id = chat
    job_db.upsert_workspace_member(workspace, user_id, "editor")
    target = _target(job_db, "home_b", user_id)
    script_path = register(studio_chat_fixtures.TEXT_SCRIPT)
    session = service.create_session(workspace, user_id, "fake-agent")
    session_id = session["id"]
    service.send_message(session_id, workspace, "history before ready")
    _wait_idle(service, session_id)

    ready_for_send = threading.Event()
    release_spawn = threading.Event()
    switching_thread: list[threading.Thread] = []

    def pause_before_spawn_return(*args, **kwargs):
        if threading.current_thread() is switching_thread[0]:
            ready_for_send.set()
            assert release_spawn.wait(timeout=30)

    monkeypatch.setattr(spawn, "warn_callback_unreachable", pause_before_spawn_return)
    errors: list[Exception] = []

    def run_switch() -> None:
        try:
            service.switch_home(session_id, workspace, _user(user_id), target, 1, "transcript-a-b")
        except Exception as exc:  # noqa: BLE001 - asserted in the main thread
            errors.append(exc)

    thread = threading.Thread(target=run_switch)
    switching_thread.append(thread)
    thread.start()
    try:
        assert ready_for_send.wait(timeout=20)
        assert service.get_session(session_id)["status"] == "idle"
        service.send_message(session_id, workspace, "first prompt races spawn return")
        _wait_idle(service, session_id)
    finally:
        release_spawn.set()
        thread.join(timeout=30)
    assert not thread.is_alive()
    assert errors == []

    prompts = [
        block.get("text", "")
        for entry in _read_sink(script_path)
        if entry.get("received", {}).get("method") == "session/prompt"
        for block in entry["received"]["params"].get("prompt", [])
    ]
    assert RESUME_TRANSCRIPT_HEADER in prompts[-1]
    assert "用户：history before ready" in prompts[-1]
    assert prompts[-1].endswith("first prompt races spawn return")


@pytest.mark.parametrize("revocation", ["viewer", "non-member", "deleted"])
def test_target_revocation_at_ready_preserves_old_home_and_reclaims_runtime(
    chat, job_db, monkeypatch, revocation
) -> None:
    service, _bus, register, workspace, user_id = chat
    job_db.upsert_workspace_member(workspace, user_id, "editor")
    target = _target(job_db, "home_b", user_id)
    register(studio_chat_fixtures.TEXT_SCRIPT)
    session = service.create_session(workspace, user_id, "fake-agent")
    session_id = session["id"]

    minted_tokens: list[str] = []
    original_mint = spawn.mint_scoped_token

    def record_mint(*args, **kwargs):
        token = original_mint(*args, **kwargs)
        minted_tokens.append(token)
        return token

    original_spawn = home_switch.spawn_session_runtime

    def revoke_then_spawn(*args, **kwargs):
        if revocation == "viewer":
            job_db.upsert_workspace_member(target, user_id, "viewer")
        elif revocation == "non-member":
            job_db.delete_workspace_member(target, user_id)
        else:
            job_db.delete_workspace(target)
        return original_spawn(*args, **kwargs)

    monkeypatch.setattr(spawn, "mint_scoped_token", record_mint)
    monkeypatch.setattr(home_switch, "spawn_session_runtime", revoke_then_spawn)
    with pytest.raises(InvalidOperationError, match="failed to start"):
        service.switch_home(
            session_id, workspace, _user(user_id), target, 1, f"revoked-{revocation}"
        )

    current = service.get_session(session_id)
    assert current["home_workspace_id"] == workspace
    assert current["home_generation"] == 1
    assert current["status"] == "error"
    intent = job_db.get_studio_chat_home_switch(session_id, f"revoked-{revocation}")
    assert intent["status"] == "failed"
    assert service.runtime(session_id) is None
    assert job_db.get_scoped_token_user(hash_token(minted_tokens[-1])) is None

    monkeypatch.setattr(home_switch, "spawn_session_runtime", original_spawn)
    resumed = service.resume_session(session_id, workspace, user_id)
    assert resumed["status"] == "idle"
    assert resumed["home_workspace_id"] == workspace
    service.send_message(session_id, workspace, "old Home remains usable")
    _wait_idle(service, session_id)
