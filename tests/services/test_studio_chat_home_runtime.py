"""Real ACP Home migration: context, idempotency, retirement and recovery."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from server.app.auth.scoped_tokens import authenticate_scoped_token
from server.app.auth.sessions import hash_token
from server.app.services.job_errors import ConflictError
from server.app.services.studio_chat_context import build_session_context
from server.app.studio_chat import home_switch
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
