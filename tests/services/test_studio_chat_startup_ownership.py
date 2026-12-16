"""Persistent startup ownership and guaranteed resource settlement (#1636)."""

from __future__ import annotations

import asyncio
import threading

import pytest

from server.app.auth.sessions import hash_token
from server.app.studio_chat import acp_session, spawn
from tests.helpers import studio_chat_fixtures, wait_for_predicate

chat = studio_chat_fixtures.chat


def _user(user_id: str) -> dict:
    return {"id": user_id, "role": "member"}


def _target(job_db, workspace_id: str, user_id: str) -> str:
    target = job_db.create_workspace(name=workspace_id, workspace_id=workspace_id)["id"]
    job_db.upsert_workspace_member(workspace_id, user_id, "editor")
    return target


def _wait_idle(service, session_id: str) -> None:
    wait_for_predicate(
        lambda: service.get_session(session_id)["status"] == "idle", timeout=20, interval=0.05
    )


def _pause_warning(monkeypatch, owner, entered, release, detail: str) -> None:
    def delayed_warning(*args, **kwargs):
        if threading.current_thread() is owner[0]:
            entered.set()
            assert release.wait(timeout=30)
            raise RuntimeError(detail)

    monkeypatch.setattr(spawn, "warn_callback_unreachable", delayed_warning)


def _join(thread: threading.Thread) -> None:
    thread.join(timeout=30)
    assert not thread.is_alive()


def test_late_resume_failure_cannot_damage_home_successor(chat, job_db, monkeypatch) -> None:
    service, _bus, register, workspace, user_id = chat
    job_db.upsert_workspace_member(workspace, user_id, "editor")
    target_b = _target(job_db, "home_b", user_id)
    target_c = _target(job_db, "home_c", user_id)
    register(studio_chat_fixtures.TEXT_SCRIPT)
    session = service.create_session(workspace, user_id, "fake-agent")
    session_id = session["id"]
    service.close_session(session_id, workspace)

    entered = threading.Event()
    release = threading.Event()
    owner: list[threading.Thread] = []
    errors: list[Exception] = []
    _pause_warning(monkeypatch, owner, entered, release, "late resume failure")

    def resume() -> None:
        try:
            service.resume_session(session_id, workspace, user_id)
        except Exception as exc:  # noqa: BLE001 - asserted in the main thread
            errors.append(exc)

    thread = threading.Thread(target=resume)
    owner.append(thread)
    thread.start()
    try:
        assert entered.wait(timeout=20)
        assert service.get_session(session_id)["status"] == "idle"
        service.switch_home(session_id, workspace, _user(user_id), target_b, 1, "resume-a-b")
        service.switch_home(session_id, workspace, _user(user_id), target_c, 2, "resume-b-c")
        successor = service.runtime(session_id)
        successor_token = successor.token
    finally:
        release.set()
        _join(thread)
    assert len(errors) == 1 and str(errors[0]) == "late resume failure"
    current = service.get_session(session_id)
    assert current["home_workspace_id"] == target_c
    assert current["home_generation"] == 3
    assert current["status"] == "idle"
    assert service.runtime(session_id) is successor
    assert not successor.closed
    assert job_db.get_scoped_token_user(hash_token(successor_token)) is not None
    service.send_message(session_id, workspace, "C remains usable")
    _wait_idle(service, session_id)


def test_late_create_failure_cannot_damage_home_successor(chat, job_db, monkeypatch) -> None:
    service, _bus, register, workspace, user_id = chat
    job_db.upsert_workspace_member(workspace, user_id, "editor")
    target = _target(job_db, "home_b", user_id)
    register(studio_chat_fixtures.TEXT_SCRIPT)
    entered = threading.Event()
    release = threading.Event()
    owner: list[threading.Thread] = []
    errors: list[Exception] = []
    _pause_warning(monkeypatch, owner, entered, release, "late create failure")
    created: list[str] = []

    def create() -> None:
        try:
            created.append(service.create_session(workspace, user_id, "fake-agent")["id"])
        except Exception as exc:  # noqa: BLE001 - asserted in the main thread
            errors.append(exc)

    thread = threading.Thread(target=create)
    owner.append(thread)
    thread.start()
    try:
        assert entered.wait(timeout=20)
        assert len(created) == 0
        with service._runtimes_lock:
            session_id = next(iter(service._runtimes))
        service.switch_home(session_id, workspace, _user(user_id), target, 1, "create-a-b")
        successor = service.runtime(session_id)
    finally:
        release.set()
        _join(thread)
    assert len(errors) == 1 and str(errors[0]) == "late create failure"
    current = service.get_session(session_id)
    assert current["home_workspace_id"] == target
    assert current["home_generation"] == 2
    assert current["status"] == "idle"
    assert service.runtime(session_id) is successor
    service.send_message(session_id, workspace, "B remains usable")
    _wait_idle(service, session_id)


def test_late_resume_failure_cannot_damage_same_home_resume(chat, monkeypatch) -> None:
    service, _bus, register, workspace, user_id = chat
    register(studio_chat_fixtures.TEXT_SCRIPT)
    session = service.create_session(workspace, user_id, "fake-agent")
    session_id = session["id"]
    service.close_session(session_id, workspace)

    entered = threading.Event()
    release = threading.Event()
    owner: list[threading.Thread] = []
    errors: list[Exception] = []
    _pause_warning(monkeypatch, owner, entered, release, "late first resume")

    def first_resume() -> None:
        try:
            service.resume_session(session_id, workspace, user_id)
        except Exception as exc:  # noqa: BLE001 - asserted in the main thread
            errors.append(exc)

    thread = threading.Thread(target=first_resume)
    owner.append(thread)
    thread.start()
    try:
        assert entered.wait(timeout=20)
        service.close_session(session_id, workspace)
        service.resume_session(session_id, workspace, user_id)
        successor = service.runtime(session_id)
    finally:
        release.set()
        _join(thread)
    assert len(errors) == 1 and str(errors[0]) == "late first resume"
    current = service.get_session(session_id)
    assert current["home_workspace_id"] == workspace
    assert current["home_generation"] == 1
    assert current["status"] == "idle"
    assert service.runtime(session_id) is successor
    service.send_message(session_id, workspace, "same-Home resume remains usable")
    _wait_idle(service, session_id)


def test_close_then_resume_starting_aba_rejects_old_failure(chat, monkeypatch) -> None:
    service, _bus, register, workspace, user_id = chat
    register(studio_chat_fixtures.TEXT_SCRIPT)
    session = service.create_session(workspace, user_id, "fake-agent")
    session_id = session["id"]
    service.close_session(session_id, workspace)

    old_ready = threading.Event()
    fail_old = threading.Event()
    second_loading = threading.Event()
    finish_second = threading.Event()
    owner: list[threading.Thread] = []
    old_errors: list[Exception] = []
    second_errors: list[Exception] = []
    _pause_warning(monkeypatch, owner, old_ready, fail_old, "stale closed resume")

    def old_resume() -> None:
        try:
            service.resume_session(session_id, workspace, user_id)
        except Exception as exc:  # noqa: BLE001 - asserted in the main thread
            old_errors.append(exc)

    old_thread = threading.Thread(target=old_resume)
    owner.append(old_thread)
    old_thread.start()
    assert old_ready.wait(timeout=20)
    service.close_session(session_id, workspace)

    original_open = acp_session.open_acp_session

    async def pause_second_ready(*args, **kwargs):
        second_loading.set()
        assert await asyncio.to_thread(finish_second.wait, timeout=30)
        return await original_open(*args, **kwargs)

    monkeypatch.setattr(acp_session, "open_acp_session", pause_second_ready)

    def second_resume() -> None:
        try:
            service.resume_session(session_id, workspace, user_id)
        except Exception as exc:  # noqa: BLE001 - asserted in the main thread
            second_errors.append(exc)

    second_thread = threading.Thread(target=second_resume)
    second_thread.start()
    try:
        assert second_loading.wait(timeout=20)
        assert service.get_session(session_id)["status"] == "starting"
        fail_old.set()
        _join(old_thread)
        assert len(old_errors) == 1 and str(old_errors[0]) == "stale closed resume"
        assert service.get_session(session_id)["status"] == "starting"
    finally:
        fail_old.set()
        finish_second.set()
        _join(old_thread)
        _join(second_thread)
    assert second_errors == []
    assert service.get_session(session_id)["status"] == "idle"
    service.send_message(session_id, workspace, "new resume owns the session")
    _wait_idle(service, session_id)


def test_resume_rotates_persistent_attempt_without_changing_home_or_public_dto(chat) -> None:
    service, _bus, register, workspace, user_id = chat
    register(studio_chat_fixtures.TEXT_SCRIPT)
    session = service.create_session(workspace, user_id, "fake-agent")
    session_id = session["id"]
    first = service.db.get_studio_chat_startup_state(session_id)
    assert first["startup_attempt_id"]
    assert "startup_attempt_id" not in service.get_session(session_id)

    service.close_session(session_id, workspace)
    assert (
        service.db.get_studio_chat_startup_state(session_id)["startup_attempt_id"]
        == first["startup_attempt_id"]
    )
    service.resume_session(session_id, workspace, user_id)
    second = service.db.get_studio_chat_startup_state(session_id)
    assert second["startup_attempt_id"] != first["startup_attempt_id"]

    service.close_session(session_id, workspace)
    service.resume_session(session_id, workspace, user_id)
    third = service.db.get_studio_chat_startup_state(session_id)
    assert third["startup_attempt_id"] not in {
        first["startup_attempt_id"],
        second["startup_attempt_id"],
    }
    current = service.get_session(session_id)
    assert current["home_workspace_id"] == workspace
    assert current["home_generation"] == 1
    assert "startup_attempt_id" not in current


def test_home_publish_and_postcommit_guard_failure_still_reclaim_old_runtime(
    chat, job_db, monkeypatch
) -> None:
    service, _bus, register, workspace, user_id = chat
    job_db.upsert_workspace_member(workspace, user_id, "editor")
    target = _target(job_db, "home_b", user_id)
    register(studio_chat_fixtures.TEXT_SCRIPT)
    session = service.create_session(workspace, user_id, "fake-agent")
    session_id = session["id"]
    old_runtime = service.runtime(session_id)
    process = old_runtime.handle._process
    acp_thread = old_runtime.handle._thread
    old_token = old_runtime.token

    original_publish = service.store.publish_session
    original_fail = job_db.fail_studio_chat_home_switch
    fail_publish = True

    def publish_with_one_fault(session_id: str) -> None:
        nonlocal fail_publish
        if fail_publish:
            fail_publish = False
            raise RuntimeError("publish failed after registry removal")
        original_publish(session_id)

    def fail_then_raise(*args, **kwargs):
        original_fail(*args, **kwargs)
        raise RuntimeError("post-commit compensation failure")

    monkeypatch.setattr(service.store, "publish_session", publish_with_one_fault)
    monkeypatch.setattr(job_db, "fail_studio_chat_home_switch", fail_then_raise)
    try:
        with pytest.raises(RuntimeError) as raised:
            service.switch_home(session_id, workspace, _user(user_id), target, 1, "publish-failure")
        wait_for_predicate(lambda: process.returncode is not None, timeout=10)
        wait_for_predicate(lambda: not acp_thread.is_alive(), timeout=10)
        assert job_db.get_scoped_token_user(hash_token(old_token)) is None
        assert service.runtime(session_id) is None
        current = service.get_session(session_id)
        assert current["home_workspace_id"] == workspace
        assert current["home_generation"] == 1
        assert current["status"] == "error"
        assert (
            job_db.get_studio_chat_home_switch(session_id, "publish-failure")["status"] == "failed"
        )
        assert str(raised.value) == "publish failed after registry removal"

        monkeypatch.setattr(service.store, "publish_session", original_publish)
        monkeypatch.setattr(job_db, "fail_studio_chat_home_switch", original_fail)
        resumed = service.resume_session(session_id, workspace, user_id)
        assert resumed["home_workspace_id"] == workspace
        service.send_message(session_id, workspace, "old Home recovered")
        _wait_idle(service, session_id)
    finally:
        monkeypatch.setattr(service.store, "publish_session", original_publish)
        monkeypatch.setattr(job_db, "fail_studio_chat_home_switch", original_fail)
        service.teardown_runtime(session_id, old_runtime, expected=old_runtime)
