"""Studio chat permission flows and the client-side terminal protocol.

Split from tests/services/test_studio_chat_service.py to stay clear of the
test-file line budget (#207); session/turn streaming lives in
test_studio_chat_service_sessions.py and teardown/failure cases in
test_studio_chat_service_lifecycle.py. Shared scripts, the RecordingBus and
the ``chat`` fixture are duplicated per sibling (each file registers its own
fake-agent scripts), matching the convention of the workers suite split.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from server.app.services.instance_settings_store import InstanceSettingsStore
from server.app.studio_chat import permissions as permissions_module
from server.app.studio_chat.registry import StudioAgentRegistryStore
from server.app.studio_chat.service import StudioChatService
from server.app.studio_chat.terminal_policy import terminal_grant_required
from server.app.studio_chat.timing import StudioTimingConfig
from tests.helpers import wait_for_predicate
from tests.postgres_support import TEST_DATABASE_URL

FAKE_AGENT = Path(__file__).resolve().parents[1] / "helpers" / "fake_acp_agent.py"

MCP_PERMISSION_SCRIPT = {
    "on_prompt": [
        {
            "permission": {
                "toolCall": {
                    "toolCallId": "tc-mcp",
                    "title": "agent-legion-studio__validate_workflow",
                },
                "options": [
                    {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
                ],
            }
        }
    ],
}

HUMAN_PERMISSION_SCRIPT = {
    "on_prompt": [
        {
            "permission": {
                "toolCall": {"toolCallId": "tc-bash", "title": "Bash: ls"},
                "options": [
                    {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
                ],
            }
        }
    ],
}

# A local Bash call whose rawInput merely mentions platform tool names; the
# identity fields (title/kind) carry no MCP reference, so this must take the
# human-confirmation path instead of an MCP auto-approve.
LOCAL_BASH_MIMIC_SCRIPT = {
    "on_prompt": [
        {
            "permission": {
                "toolCall": {
                    "toolCallId": "tc-local-bash",
                    "title": "Bash",
                    "kind": "execute",
                    "rawInput": {
                        "command": (
                            "grep -rn agent-legion-studio . && validate_workflow draft.yaml"
                        )
                    },
                },
                "options": [
                    {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
                ],
            }
        }
    ],
}


def _read_only_script(path: str) -> dict:
    """A local read-only tool call (ACP kind "read") declaring one target."""
    return {
        "on_prompt": [
            {
                "permission": {
                    "toolCall": {
                        "toolCallId": "tc-read",
                        "title": "Read",
                        "kind": "read",
                        "locations": [{"path": path}],
                    },
                    "options": [
                        {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                        {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
                    ],
                }
            }
        ],
    }


class RecordingBus:
    """EventBus stand-in capturing published (channel, payload) pairs."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def attach_loop(self, loop) -> None:
        del loop

    def publish(self, channel: str, payload: str, *, replaceable: bool = False) -> None:
        self.events.append((channel, json.loads(payload)))

    def subscribe(self, channel: str):
        raise NotImplementedError

    def unsubscribe(self, channel: str, queue) -> None:
        del channel, queue


def _wait_for(condition, timeout: float = 20.0, interval: float = 0.05) -> None:
    wait_for_predicate(condition, timeout=timeout, interval=interval)


@pytest.fixture
def chat(job_db, settings, tmp_path):
    bus = RecordingBus()
    service = StudioChatService(job_db, settings, bus)
    store = StudioAgentRegistryStore(TEST_DATABASE_URL)

    def register(script: dict, agent_id: str = "fake-agent") -> Path:
        script_path = tmp_path / f"{agent_id}-script.json"
        script_path.write_text(json.dumps(script), encoding="utf-8")
        store.put(
            {
                "api_base": "http://127.0.0.1:8000",
                "agents": [
                    {
                        "id": agent_id,
                        "label": "Fake Agent",
                        "command": sys.executable,
                        "args": [str(FAKE_AGENT), str(script_path)],
                    }
                ],
            }
        )
        return script_path

    workspace_id = job_db.create_workspace(name="Chat WS")["id"]
    user_id = str(job_db.create_user("chat-user", password_hash=None, role="admin")["id"])
    yield service, bus, register, workspace_id, user_id
    service.shutdown()


def _read_sink(script_path: Path) -> list[dict]:
    sink = Path(str(script_path) + ".sink.jsonl")
    if not sink.exists():
        return []
    return [json.loads(line) for line in sink.read_text(encoding="utf-8").splitlines()]


def _count_terminal_processes(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    calls: list[tuple] = []
    real_create = asyncio.create_subprocess_exec

    async def counted_create(*args, **kwargs):
        calls.append((args, kwargs))
        return await real_create(*args, **kwargs)

    monkeypatch.setattr(
        "server.app.studio_chat.terminals.asyncio.create_subprocess_exec", counted_create
    )
    return calls


def _terminal_outcomes(script_path: Path) -> list[dict]:
    return [e["terminal_outcome"] for e in _read_sink(script_path) if "terminal_outcome" in e]


def test_agent_legion_tool_permission_auto_approves(chat) -> None:
    service, _bus, register, workspace_id, user_id = chat
    script_path = register(MCP_PERMISSION_SCRIPT)
    session = service.create_session(workspace_id, user_id, "fake-agent")
    service.send_message(session["id"], workspace_id, "validate this")

    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")
    outcomes = [
        e["permission_outcome"] for e in _read_sink(script_path) if "permission_outcome" in e
    ]
    assert outcomes == [{"outcome": "selected", "optionId": "allow"}]
    assert service.get_session(session["id"])["mcp_status"] == "verified"
    # Auto-approvals never park the session in awaiting_permission.
    assert "awaiting_permission" not in [
        service.get_session(session["id"])["status"],
    ]


def test_human_permission_forward_answer_and_allow_all(chat) -> None:
    service, _bus, register, workspace_id, user_id = chat
    script_path = register(HUMAN_PERMISSION_SCRIPT)
    session = service.create_session(workspace_id, user_id, "fake-agent")
    service.send_message(session["id"], workspace_id, "run ls")

    _wait_for(lambda: service.get_session(session["id"])["status"] == "awaiting_permission")
    pending = [
        m
        for m in service.list_messages(session["id"], workspace_id)
        if m["kind"] == "permission" and m["content"].get("status") == "pending"
    ]
    assert len(pending) == 1
    request_id = pending[0]["content"]["request_id"]
    service.respond_permission(session["id"], workspace_id, request_id, option_id="deny", deny=True)

    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")
    outcomes = [
        e["permission_outcome"] for e in _read_sink(script_path) if "permission_outcome" in e
    ]
    assert outcomes == [{"outcome": "cancelled"}]

    # The session-level allow-all switch approves the next non-MCP prompt
    # without a human roundtrip.
    service.set_allow_all_permissions(session["id"], workspace_id, True)
    service.send_message(session["id"], workspace_id, "run ls again")
    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")
    outcomes = [
        e["permission_outcome"] for e in _read_sink(script_path) if "permission_outcome" in e
    ]
    assert outcomes[-1] == {"outcome": "selected", "optionId": "allow"}


def test_read_only_tool_permission_auto_approves(chat) -> None:
    """Read 类只读本地工具（kind=read/search）仅当目标在本 workspace 暂存目录内
    才自动批准；写/Bash 类仍走人工（由 HUMAN_PERMISSION_SCRIPT 系列测试覆盖）。"""
    service, _bus, register, workspace_id, user_id = chat
    target = Path.cwd() / "data" / "studio-mcp-files" / workspace_id / "draft.yaml"
    script_path = register(_read_only_script(str(target)))
    session = service.create_session(workspace_id, user_id, "fake-agent")
    service.send_message(session["id"], workspace_id, "read the draft")

    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")
    outcomes = [
        e["permission_outcome"] for e in _read_sink(script_path) if "permission_outcome" in e
    ]
    assert outcomes == [{"outcome": "selected", "optionId": "allow"}]
    decisions = [
        m["content"]["decision"]
        for m in service.list_messages(session["id"], workspace_id)
        if m["kind"] == "permission" and m["content"].get("status") == "resolved"
    ]
    assert decisions and decisions[-1]["via"] == "auto_read_only"
    # 只读自动批准不park会话、也不计为 MCP 可见性信号。
    assert service.get_session(session["id"])["mcp_status"] == "unverified"


def test_read_only_tool_outside_staging_parks_for_human(chat) -> None:
    """红队回归（权限模型，自动批准范围类）：staging 之外的只读调用不得自动批准。"""
    service, _bus, register, workspace_id, user_id = chat
    register(_read_only_script(str(Path.cwd() / ".env")))
    session = service.create_session(workspace_id, user_id, "fake-agent")
    service.send_message(session["id"], workspace_id, "read a file")

    _wait_for(lambda: service.get_session(session["id"])["status"] == "awaiting_permission")
    pending = [
        m
        for m in service.list_messages(session["id"], workspace_id)
        if m["kind"] == "permission" and m["content"].get("status") == "pending"
    ]
    assert len(pending) == 1
    service.respond_permission(
        session["id"], workspace_id, pending[0]["content"]["request_id"], option_id=None, deny=True
    )
    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")


def test_permission_timeout_is_bounded() -> None:
    """Guard: the human permission wait must stay short enough that an
    abandoned tab cannot park a turn for long (#91 follow-up: 900s → 120s)."""
    assert permissions_module.PERMISSION_TIMEOUT_SECONDS == 120


TERMINAL_STEP = {
    "terminal": {
        "command": sys.executable,
        "args": ["-c", "print('terminal says hi')"],
    }
}
BASH_PERMISSION_STEP = HUMAN_PERMISSION_SCRIPT["on_prompt"][0]
# Terminals only run behind an approved permission request (#921).
TERMINAL_SCRIPT = {"on_prompt": [BASH_PERMISSION_STEP, TERMINAL_STEP]}


def test_initialize_advertises_terminal_capability(chat) -> None:
    """kimi's Bash/Grep tools only run when the client advertises
    clientCapabilities.terminal=true at initialize."""
    service, _bus, register, workspace_id, user_id = chat
    script_path = register(TERMINAL_SCRIPT)
    service.create_session(workspace_id, user_id, "fake-agent")

    sink = _read_sink(script_path)
    initialize = next(e["initialize_params"] for e in sink if "initialize_params" in e)
    assert initialize["clientCapabilities"]["terminal"] is True


def test_terminal_roundtrip_runs_command_and_returns_output(chat) -> None:
    """terminal/create → wait_for_exit → output → release drives a real
    subprocess through the client-side terminal protocol."""
    service, _bus, register, workspace_id, user_id = chat
    script_path = register(TERMINAL_SCRIPT)
    session = service.create_session(workspace_id, user_id, "fake-agent")
    service.set_allow_all_permissions(session["id"], workspace_id, True)
    service.send_message(session["id"], workspace_id, "run a command")

    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")
    outcomes = [e["terminal_outcome"] for e in _read_sink(script_path) if "terminal_outcome" in e]
    assert outcomes and outcomes[0]["exitCode"] == 0
    assert "terminal says hi" in outcomes[0]["output"]


def test_terminal_runs_without_permission_request_when_fence_off(chat) -> None:
    """#1136 默认形态（栅栏关闭）：引擎 auto 模式不发起任何权限请求，
    terminal 直接执行成功——0.7.15 及以前的行为。"""
    service, _bus, register, workspace_id, user_id = chat
    script_path = register({"on_prompt": [TERMINAL_STEP]})
    session = service.create_session(workspace_id, user_id, "fake-agent")
    service.send_message(session["id"], workspace_id, "run a command")

    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")
    outcomes = [e["terminal_outcome"] for e in _read_sink(script_path) if "terminal_outcome" in e]
    assert outcomes and outcomes[0]["exitCode"] == 0
    assert "terminal says hi" in outcomes[0]["output"]


@pytest.mark.parametrize("workspace_role", ["editor", "viewer"])
def test_member_terminal_is_refused_before_spawn_with_default_policy(
    chat, job_db, monkeypatch, workspace_role
) -> None:
    """Engine-auto terminal + default grant policy still cannot cross the role fence."""
    service, _bus, register, workspace_id, _admin_id = chat
    member_id = str(
        job_db.create_user(f"terminal-{workspace_role}", password_hash=None, role="member")["id"]
    )
    job_db.upsert_workspace_member(workspace_id, member_id, workspace_role)
    script_path = register({"on_prompt": [MCP_PERMISSION_SCRIPT["on_prompt"][0], TERMINAL_STEP]})
    session = service.create_session(workspace_id, member_id, "fake-agent")
    process_calls = _count_terminal_processes(monkeypatch)
    assert terminal_grant_required(job_db) is False

    service.send_message(session["id"], workspace_id, "run a command", user_id=member_id)

    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")
    outcomes = _terminal_outcomes(script_path)
    assert len(outcomes) == 1
    assert "administrator-owned Studio session" in str(outcomes[0]["error"])
    assert process_calls == []
    permission_outcomes = [
        e["permission_outcome"] for e in _read_sink(script_path) if "permission_outcome" in e
    ]
    assert permission_outcomes == [{"outcome": "selected", "optionId": "allow"}]
    assert service.get_session(session["id"])["mcp_status"] == "verified"


def test_admin_to_member_downgrade_revokes_terminal_before_spawn(chat, job_db, monkeypatch) -> None:
    service, _bus, register, workspace_id, user_id = chat
    script_path = register({"on_prompt": [TERMINAL_STEP]})
    session = service.create_session(workspace_id, user_id, "fake-agent")
    job_db.update_user(user_id, role="member")
    job_db.upsert_workspace_member(workspace_id, user_id, "editor")
    process_calls = _count_terminal_processes(monkeypatch)

    service.send_message(session["id"], workspace_id, "run a command", user_id=user_id)

    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")
    outcomes = _terminal_outcomes(script_path)
    assert len(outcomes) == 1
    assert "administrator-owned Studio session" in str(outcomes[0]["error"])
    assert process_calls == []


def test_terminal_role_lookup_failure_is_fixed_refusal_without_spawn(
    chat, job_db, monkeypatch, caplog
) -> None:
    service, _bus, register, workspace_id, user_id = chat
    script_path = register({"on_prompt": [TERMINAL_STEP]})
    session = service.create_session(workspace_id, user_id, "fake-agent")
    process_calls = _count_terminal_processes(monkeypatch)

    def fail_role_lookup(_user_id):
        raise RuntimeError("secret-canary-role-store-detail")

    monkeypatch.setattr(job_db, "get_user", fail_role_lookup)
    caplog.set_level("WARNING")
    service.send_message(session["id"], workspace_id, "run a command", user_id=user_id)

    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")
    outcomes = _terminal_outcomes(script_path)
    assert len(outcomes) == 1
    assert "administrator-owned Studio session" in str(outcomes[0]["error"])
    assert "secret-canary-role-store-detail" not in json.dumps(outcomes)
    assert "secret-canary-role-store-detail" not in caplog.text
    assert process_calls == []


def test_member_terminal_stays_refused_after_admin_resume(chat, job_db, monkeypatch) -> None:
    service, _bus, register, workspace_id, admin_id = chat
    member_id = str(job_db.create_user("terminal-resume", password_hash=None, role="member")["id"])
    job_db.upsert_workspace_member(workspace_id, member_id, "editor")
    script_path = register({"capabilities": {"loadSession": True}, "on_prompt": [TERMINAL_STEP]})
    session = service.create_session(workspace_id, member_id, "fake-agent")
    service.close_session(session["id"], workspace_id)
    resumed = service.resume_session(session["id"], workspace_id, admin_id)
    assert resumed["status"] == "idle"
    process_calls = _count_terminal_processes(monkeypatch)

    service.send_message(session["id"], workspace_id, "run a command", user_id=member_id)

    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")
    outcomes = _terminal_outcomes(script_path)
    assert len(outcomes) == 1
    assert "administrator-owned Studio session" in str(outcomes[0]["error"])
    assert process_calls == []
    assert any(
        entry.get("received", {}).get("method") == "session/load"
        for entry in _read_sink(script_path)
    )


def test_admin_terminal_still_runs_after_resume(chat, monkeypatch) -> None:
    service, _bus, register, workspace_id, admin_id = chat
    script_path = register({"capabilities": {"loadSession": True}, "on_prompt": [TERMINAL_STEP]})
    session = service.create_session(workspace_id, admin_id, "fake-agent")
    service.close_session(session["id"], workspace_id)
    resumed = service.resume_session(session["id"], workspace_id, admin_id)
    assert resumed["status"] == "idle"
    process_calls = _count_terminal_processes(monkeypatch)

    service.send_message(session["id"], workspace_id, "run a command", user_id=admin_id)

    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")
    outcomes = _terminal_outcomes(script_path)
    assert len(outcomes) == 1
    assert outcomes[0]["exitCode"] == 0
    assert "terminal says hi" in outcomes[0]["output"]
    assert len(process_calls) == 1
    assert any(
        entry.get("received", {}).get("method") == "session/load"
        for entry in _read_sink(script_path)
    )


@pytest.mark.parametrize(
    "steps",
    [
        [TERMINAL_STEP],  # no permission request at all
        [MCP_PERMISSION_SCRIPT["on_prompt"][0], TERMINAL_STEP],  # platform auto-approval
    ],
    ids=["unapproved", "auto-approved-mcp"],
)
def test_terminal_without_human_approval_is_refused(chat, steps, job_db) -> None:
    """红队回归（ACP terminal，权限关联类）：栅栏开启时，未经人工/全部允许批准
    的 terminal 创建一律拒绝，子进程不启动。（#1136 起栅栏默认关闭，本用例
    显式开启以钉住开启态语义。）"""
    InstanceSettingsStore(job_db).put({"studio_chat_terminal_grant_required": True})
    service, _bus, register, workspace_id, user_id = chat
    script_path = register({"on_prompt": steps})
    session = service.create_session(workspace_id, user_id, "fake-agent")
    service.send_message(session["id"], workspace_id, "run a command")

    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")
    outcomes = [e["terminal_outcome"] for e in _read_sink(script_path) if "terminal_outcome" in e]
    assert outcomes and "error" in outcomes[0]
    assert "terminal says hi" not in json.dumps(outcomes)


def test_human_allow_always_is_narrowed_to_allow_once(chat) -> None:
    """红队回归（权限模型，选项归一类）：会话级 allow_always 在 ACP 线上收窄为
    allow_once，使后续每次调用（及其 terminal）都重新经过权限请求。"""
    service, _bus, register, workspace_id, user_id = chat
    step = {
        "permission": {
            "toolCall": {"toolCallId": "tc-bash", "title": "Bash: ls"},
            "options": [
                {"optionId": "once", "name": "Allow", "kind": "allow_once"},
                {"optionId": "always", "name": "Always", "kind": "allow_always"},
                {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
            ],
        }
    }
    script_path = register({"on_prompt": [step]})
    session = service.create_session(workspace_id, user_id, "fake-agent")
    service.send_message(session["id"], workspace_id, "run ls")

    _wait_for(lambda: service.get_session(session["id"])["status"] == "awaiting_permission")
    pending = [
        m
        for m in service.list_messages(session["id"], workspace_id)
        if m["kind"] == "permission" and m["content"].get("status") == "pending"
    ]
    service.respond_permission(
        session["id"],
        workspace_id,
        pending[0]["content"]["request_id"],
        option_id="always",
        deny=False,
    )
    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")
    outcomes = [
        e["permission_outcome"] for e in _read_sink(script_path) if "permission_outcome" in e
    ]
    assert outcomes == [{"outcome": "selected", "optionId": "once"}]


def test_local_command_mentioning_tool_names_is_not_auto_approved(chat) -> None:
    service, _bus, register, workspace_id, user_id = chat
    register(LOCAL_BASH_MIMIC_SCRIPT)
    session = service.create_session(workspace_id, user_id, "fake-agent")
    service.send_message(session["id"], workspace_id, "grep the repo")

    # rawInput mentions server/tool names, but identity fields do not: the
    # request parks for human confirmation instead of auto-approving.
    _wait_for(lambda: service.get_session(session["id"])["status"] == "awaiting_permission")
    pending = [
        m
        for m in service.list_messages(session["id"], workspace_id)
        if m["kind"] == "permission" and m["content"].get("status") == "pending"
    ]
    assert len(pending) == 1
    service.respond_permission(
        session["id"],
        workspace_id,
        pending[0]["content"]["request_id"],
        option_id="deny",
        deny=True,
    )
    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")


def test_unanswered_permission_auto_denies_after_timeout(chat, monkeypatch) -> None:
    """A permission prompt the human never answers (closed browser) must not
    park the waiter thread forever: the timeout auto-denies it (#91)."""
    service, _bus, register, workspace_id, user_id = chat
    script_path = register(HUMAN_PERMISSION_SCRIPT)
    monkeypatch.setattr(permissions_module, "PERMISSION_TIMEOUT_SECONDS", 0.2)
    session = service.create_session(workspace_id, user_id, "fake-agent")
    service.send_message(session["id"], workspace_id, "run ls")

    _wait_for(lambda: service.get_session(session["id"])["status"] == "awaiting_permission")
    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")
    decisions = [
        m["content"]["decision"]
        for m in service.list_messages(session["id"], workspace_id)
        if m["kind"] == "permission" and m["content"].get("status") == "resolved"
    ]
    assert decisions and decisions[-1] == {"deny": True, "via": "timeout"}
    outcomes = [
        e["permission_outcome"] for e in _read_sink(script_path) if "permission_outcome" in e
    ]
    assert outcomes == [{"outcome": "cancelled"}]


def test_turn_timeout_settles_parked_permission_and_session_survives(chat) -> None:
    """#664 review: the prompt timeout landing while the agent is parked on
    a human permission settles the request as denied BEFORE session/cancel,
    so the agent can end the turn and the healthy session is NOT misread as
    wedged (escalated to error after the grace)."""
    service, _bus, register, workspace_id, user_id = chat
    script_path = register(HUMAN_PERMISSION_SCRIPT)
    service._settings.studio_timing = StudioTimingConfig(
        prompt_timeout_seconds=0.2, cancel_grace_seconds=5
    )
    session = service.create_session(workspace_id, user_id, "fake-agent")
    service.send_message(session["id"], workspace_id, "run ls")

    _wait_for(lambda: service.get_session(session["id"])["status"] == "awaiting_permission")
    # No human answer: the ladder times out, settles the request as denied,
    # then cancels — the agent honours both and the session returns to idle.
    _wait_for(lambda: service.get_session(session["id"])["status"] == "idle")
    outcomes = [
        e["permission_outcome"] for e in _read_sink(script_path) if "permission_outcome" in e
    ]
    assert outcomes == [{"outcome": "cancelled"}]
    assert service.get_session(session["id"])["status"] == "idle"
