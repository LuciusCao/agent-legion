"""Deterministic natural-language ACP dialogue over real HTTP MCP."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import uvicorn

from server.app.services.workflow_revisions import WorkflowRevisionService
from tests.helpers import load_builtin_definition, wait_for_predicate

HOME = "dialogue_home"
A = "dialogue_a"
B = "dialogue_b"
PROMPT = "请依次读取 dialogue_a、dialogue_b、dialogue_a，并为 dialogue_b 保存待确认草稿"

_AGENT_SOURCE = r"""
import hashlib
import json
import sys
import urllib.request

sink_path = sys.argv[1] + ".sink.jsonl"
mcp = None
sequence = []
pinned_credential = None
first_mcp_session = None
evidence = {"credential_reused": True, "mcp_session_reused": True}


def send(message):
    if mcp is not None:
        token = mcp["headers"].get("Authorization", "").removeprefix("Bearer ")
        assert not token or token not in json.dumps(message, ensure_ascii=False)
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def sink(record):
    with open(sink_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def sse(body):
    for line in body.splitlines():
        if line.startswith("data:"):
            return json.loads(line[len("data:"):].strip())
    raise RuntimeError("MCP response had no SSE data")


def post(payload, session_id=None):
    global pinned_credential
    credential = json.dumps(mcp["headers"], sort_keys=True).encode()
    current_digest = hashlib.sha256(credential).digest()
    if pinned_credential is None:
        pinned_credential = current_digest
    evidence["credential_reused"] &= current_digest == pinned_credential
    if session_id is not None and first_mcp_session is not None:
        evidence["mcp_session_reused"] &= session_id == first_mcp_session
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        **mcp["headers"],
    }
    if session_id is not None:
        headers["Mcp-Session-Id"] = session_id
    request = urllib.request.Request(
        mcp["url"], data=json.dumps(payload).encode(), headers=headers, method="POST"
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read().decode()
        return response.status, response.headers.get("mcp-session-id"), body


def initialize_mcp():
    global first_mcp_session
    status, session_id, body = post({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "deterministic-dialogue", "version": "1"},
        },
    })
    assert status == 200 and session_id
    first_mcp_session = session_id
    sse(body)
    status, _, _ = post(
        {"jsonrpc": "2.0", "method": "notifications/initialized"}, session_id
    )
    assert status == 202
    return session_id


def call_tool(mcp_session, request_id, name, arguments):
    status, _, body = post({
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }, mcp_session)
    assert status == 200
    result = sse(body)["result"]
    assert not result.get("isError"), result
    return result["content"][0]["text"]


def notify_tool(acp_session, call_id, name, arguments, output):
    send({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": acp_session, "update": {
            "sessionUpdate": "tool_call",
            "toolCallId": call_id,
            "title": name,
            "status": "in_progress",
            "rawInput": arguments,
        }},
    })
    send({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": acp_session, "update": {
            "sessionUpdate": "tool_call_update",
            "toolCallId": call_id,
            "status": "completed",
            "rawOutput": [{"type": "text", "text": output}],
        }},
    })


def run_prompt(acp_session):
    global mcp
    mcp_session = initialize_mcp()
    definition_b = None
    for index, target in enumerate(("dialogue_a", "dialogue_b", "dialogue_a"), 1):
        arguments = {"target_workspace_id": target}
        output = call_tool(mcp_session, 10 + index, "get_target_active_workflow", arguments)
        payload = json.loads(output)
        assert payload["revision"]["workspace_id"] == target
        if target == "dialogue_b":
            definition_b = payload["definition_yaml"]
        sequence.append((target, "get_target_active_workflow"))
        notify_tool(acp_session, f"read-{index}", "get_target_active_workflow", arguments, output)
    arguments = {
        "target_workspace_id": "dialogue_b",
        "definition_yaml": definition_b,
        "expected_base_generation": 0,
        "idempotency_key": "deterministic-dialogue-draft-v1",
    }
    output = call_tool(mcp_session, 20, "request_workflow_draft_save", arguments)
    request = json.loads(output)["request"]
    assert request["status"] == "pending" and request["target_workspace_id"] == "dialogue_b"
    sequence.append(("dialogue_b", "request_workflow_draft_save"))
    notify_tool(
        acp_session,
        "draft-b",
        "mcp__agent-legion-studio__request_workflow_draft_save",
        arguments,
        output,
    )
    sink({
        "sequence": sequence,
        **evidence,
        "request_id": request["id"],
    })
    send({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": acp_session, "update": {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "A→B→A 已读取；B 的草稿请求等待确认。"},
        }},
    })


for line in sys.stdin.buffer:
    message = json.loads(line)
    method = message.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": message["id"], "result": {
            "protocolVersion": message["params"].get("protocolVersion", 1),
            "agentCapabilities": {"loadSession": False, "mcpCapabilities": {"http": True}},
            "agentInfo": {"name": "deterministic-dialogue", "title": "Deterministic dialogue", "version": "1"},
        }})
    elif method == "session/new":
        server = message["params"]["mcpServers"][0]
        mcp = {
            "url": server["url"],
            "headers": {item["name"]: item["value"] for item in server["headers"]},
        }
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"sessionId": "dialogue-acp"}})
    elif method == "session/prompt":
        prompt_text = json.dumps(message["params"].get("prompt", []), ensure_ascii=False)
        assert "请依次读取 dialogue_a、dialogue_b、dialogue_a，并为 dialogue_b 保存待确认草稿" in prompt_text
        acp_session = message["params"].get("sessionId", "dialogue-acp")
        run_prompt(acp_session)
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"stopReason": "end_turn"}})
    elif method is not None and "id" in message:
        send({"jsonrpc": "2.0", "id": message["id"], "result": {}})
"""


@contextlib.contextmanager
def _run_server(app):
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=0,
            log_level="warning",
            access_log=False,
            loop="asyncio",
        )
    )

    def serve() -> None:
        asyncio.run(server.serve())

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        port = None
        while time.monotonic() < deadline:
            servers = getattr(server, "servers", None)
            if servers:
                port = servers[0].sockets[0].getsockname()[1]
                break
            time.sleep(0.05)
        if port is None:
            raise RuntimeError("Uvicorn server did not start")
        yield f"http://127.0.0.1:{port}", app
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive()


def _post(client: httpx.Client, path: str, payload: dict, *, expected: int = 200) -> httpx.Response:
    response = client.post(path, json=payload)
    assert response.status_code == expected, response.text
    return response


def _session_url(session_id: str) -> str:
    return f"/api/workspaces/{HOME}/studio-chat/sessions/{session_id}"


def _tool_request(message: dict) -> dict:
    content = message["content"]
    output = content["rawOutput"]
    return json.loads(output[0]["text"])["request"]


@pytest.mark.full_gate
def test_deterministic_acp_dialogue_reads_a_b_a_and_confirms_target_b(
    tmp_path, job_db, app_factory
) -> None:
    agent_path = tmp_path / "deterministic_dialogue_agent.py"
    agent_path.write_text(_AGENT_SOURCE, encoding="utf-8")
    with _run_server(app_factory()) as (base_url, _app):
        admin = httpx.Client(base_url=base_url, trust_env=False, timeout=30)
        editor = httpx.Client(base_url=base_url, trust_env=False, timeout=30)
        session_id = None
        try:
            _post(admin, "/api/auth/bootstrap", {"username": "admin", "password": "admin-pw"})
            admin.headers["x-agent-legion-request"] = "1"
            for workspace_id in (HOME, A, B):
                _post(admin, "/api/workspaces", {"id": workspace_id, "name": workspace_id})
                definition = replace(
                    load_builtin_definition("education_video_problems_generation"),
                    key=workspace_id,
                    label=f"Workflow {workspace_id}",
                )
                WorkflowRevisionService(job_db).ensure_active_revision(workspace_id, definition)
            member = _post(
                admin,
                "/api/users",
                {"username": "dialogue-editor", "password": "pw1", "role": "member"},
                expected=201,
            ).json()
            for workspace_id, role in ((HOME, "editor"), (A, "viewer"), (B, "editor")):
                response = admin.put(
                    f"/api/workspaces/{workspace_id}/members",
                    json={"user_id": member["id"], "role": role},
                )
                assert response.status_code == 200, response.text
            registered = admin.put(
                "/api/admin/studio-agents",
                json={
                    "api_base": base_url,
                    "agents": [
                        {
                            "id": "deterministic-dialogue",
                            "label": "Deterministic dialogue",
                            "command": sys.executable,
                            "args": [str(agent_path), str(agent_path)],
                        }
                    ],
                },
            )
            assert registered.status_code == 200, registered.text
            _post(editor, "/api/auth/login", {"username": "dialogue-editor", "password": "pw1"})
            editor.headers["x-agent-legion-request"] = "1"
            session_id = _post(
                editor,
                f"/api/workspaces/{HOME}/studio-chat/sessions",
                {"agent_id": "deterministic-dialogue", "title": "A B A"},
            ).json()["session"]["id"]
            _post(editor, f"{_session_url(session_id)}/messages", {"text": PROMPT})
            wait_for_predicate(
                lambda: editor.get(_session_url(session_id)).json()["session"]["status"] == "idle",
                timeout=45,
                interval=0.1,
            )

            messages = editor.get(f"{_session_url(session_id)}/messages").json()["messages"]
            cards = [row for row in messages if row["kind"] == "tool_call"]
            assert [row["content"]["title"] for row in cards] == [
                "get_target_active_workflow",
                "get_target_active_workflow",
                "get_target_active_workflow",
                "mcp__agent-legion-studio__request_workflow_draft_save",
            ]
            request = _tool_request(cards[-1])
            assert request["status"] == "pending"
            assert request["target_workspace_id"] == B
            assert job_db.get_workspace_workflow_draft_state(B)["definition_yaml"] is None
            session = editor.get(_session_url(session_id)).json()["session"]
            assert session["workspace_id"] == HOME
            assert session["home_workspace_id"] == HOME

            bff_path = f"/api/workspaces/{HOME}/studio-chat/action-requests/{request['id']}"
            current = editor.get(bff_path).json()["request"]
            assert current["payload_hash"] == request["payload_hash"]
            confirmation = {
                "expected_payload_hash": current["payload_hash"],
                "expected_version": current["version"],
                "confirmation_key": "deterministic-dialogue-confirm-v1",
            }
            confirmed = editor.post(
                f"/api/studio-agent/action-requests/{request['id']}/confirm",
                json=confirmation,
            )
            assert confirmed.status_code == 200, confirmed.text
            receipt = confirmed.json()["request"]
            assert receipt["status"] == "confirmed"
            assert receipt["result"]["workflow_generation"] == 1
            replay = editor.post(
                f"/api/studio-agent/action-requests/{request['id']}/confirm",
                json=confirmation,
            )
            assert replay.status_code == 200, replay.text
            assert replay.json()["request"]["result"] == receipt["result"]
            assert int(job_db.get_workspace_workflow_draft_state(B)["generation"]) == 1
            assert job_db.get_workspace_workflow_draft_state(A)["definition_yaml"] is None
            assert job_db.get_workspace_workflow_draft_state(HOME)["definition_yaml"] is None

            sink = Path(str(agent_path) + ".sink.jsonl").read_text(encoding="utf-8")
            evidence = json.loads(sink)
            assert evidence["sequence"] == [
                [A, "get_target_active_workflow"],
                [B, "get_target_active_workflow"],
                [A, "get_target_active_workflow"],
                [B, "request_workflow_draft_save"],
            ]
            assert evidence["credential_reused"] is True
            assert evidence["mcp_session_reused"] is True
            assert evidence["request_id"] == request["id"]
        finally:
            if session_id is not None:
                with contextlib.suppress(Exception):
                    editor.delete(_session_url(session_id))
            editor.close()
            admin.close()
