"""exit 1 终态模型错误的双证据归因、恢复与脱敏回归（#845）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from server.app.services.failure_classification import classify_failure
from tests.workers.upload_queue_testlib import QueueFakeClient, _execution_dir, _queue, _task
from worker.upload import queue as upload_queue
from worker.upload.prepare import prepare_or_failed
from worker.upload.queue import PENDING_FILENAME

pytestmark = pytest.mark.no_db

_SENSITIVE = "provider call failed: unexpected finish_reason `sensitive`"
_TRANSPORT = (
    "provider call failed (transient): transport error: error decoding response body "
    "(error reading a body from connection <== unexpected EOF during chunk size line)"
)


def _error(message: str) -> dict:
    return {
        "type": "message_end",
        "message": {
            "role": "assistant",
            "stopReason": "error",
            "errorMessage": message,
        },
    }


def _end(error: str | None = None, reason: str | None = None) -> dict:
    event: dict = {"type": "agent_end"}
    if error is not None:
        event["error"] = error
    if reason is not None:
        event["reason"] = reason
    return event


def _report(
    work_root: Path,
    events: list[dict],
    *,
    exit_code: int = 1,
    stderr: tuple[str, ...] = (),
) -> dict:
    _execution_dir(work_root)
    (work_root / "exec-1" / "job" / "output.json").unlink()
    run_dir = work_root / "exec-1" / "job" / "runs" / "node_a" / "worker"
    lines = [*stderr, *(json.dumps(event) for event in events)]
    (run_dir / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    client = QueueFakeClient()
    queue = _queue(client)
    queue.submit(_task(work_root, exit_code=exit_code, command=("velites",)))
    queue.shutdown()
    return client.reports[0]


def _prepare_then_restore(
    work_root: Path, events: list[dict], *, exit_code: int = 1
) -> tuple[dict, str, dict]:
    _execution_dir(work_root)
    (work_root / "exec-1" / "job" / "output.json").unlink()
    run_dir = work_root / "exec-1" / "job" / "runs" / "node_a" / "worker"
    events_path = run_dir / "events.jsonl"
    events_path.write_text(
        "\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8"
    )
    task = _task(work_root, exit_code=exit_code, command=("velites",))
    first, _, _ = prepare_or_failed(task)
    compressed = events_path.read_text(encoding="utf-8")
    (work_root / "exec-1" / PENDING_FILENAME).write_text(
        json.dumps(task.to_json()), encoding="utf-8"
    )
    client = QueueFakeClient()
    queue = _queue(client)
    assert queue.restore(work_root) == 1
    queue.shutdown()
    return first, compressed, client.reports[0]


def test_sensitive_terminal_error_survives_missing_output_exit(tmp_path: Path) -> None:
    report = _report(tmp_path / "work", [_error(_SENSITIVE), _end(_SENSITIVE)])

    assert report["status"] == "failed"
    assert report["exit_code"] == 1
    assert report["error_message"] == _SENSITIVE
    assert classify_failure(report["exit_code"], report["error_message"]) == (
        "business",
        "provider_content_filter",
    )


def test_transport_exhaustion_reports_final_error_not_previous_retry(tmp_path: Path) -> None:
    first = "provider call failed (transient): transport error: first connection EOF"
    retry_stderr = f"velites: transient provider error (attempt 1/2), retrying in 1ms: {first}"
    report = _report(
        tmp_path / "work",
        [
            _error(first),
            {"type": "auto_retry_start", "attempt": 1, "maxAttempts": 2, "error": first},
            _error(_TRANSPORT),
            _end(_TRANSPORT),
        ],
        stderr=(retry_stderr,),
    )

    assert report["status"] == "failed"
    assert report["error_message"] == _TRANSPORT
    assert report["agent_stderr_tail"] == retry_stderr
    assert classify_failure(report["exit_code"], report["error_message"]) == (
        "technical",
        "provider_stream",
    )


def test_recovered_retry_clears_terminal_error_attribution(tmp_path: Path) -> None:
    recovered = [
        _error(_TRANSPORT),
        {"type": "auto_retry_start", "attempt": 1, "maxAttempts": 2},
        {
            "type": "message_end",
            "message": {"role": "assistant", "stopReason": "stop"},
        },
        _end(),
    ]

    report = _report(tmp_path / "work", recovered)

    assert report["status"] == "failed"
    assert report["error_message"] == "Agent process exited 1"


@pytest.mark.parametrize(
    ("events", "stderr", "expected"),
    [
        (
            [_error(_TRANSPORT)],
            (),
            "Agent process exited 1",
        ),
        (
            [_error(_TRANSPORT), _end("provider call failed: a different error")],
            (),
            "Agent process exited 1",
        ),
        (
            [_error(_TRANSPORT), {"type": "auto_retry_start", "attempt": 1}],
            ("thread panicked at src/main.rs:42: connection lost",),
            "Agent process exited 1: thread panicked at src/main.rs:42: connection lost",
        ),
        (
            [_error(_TRANSPORT), _end(_TRANSPORT), {"type": "session", "sessionId": "later"}],
            (),
            "Agent process exited 1",
        ),
    ],
    ids=("agent-end-missing", "agent-end-mismatch", "early-error-then-crash", "event-after-end"),
)
def test_unconfirmed_model_error_keeps_exit_attribution(
    tmp_path: Path, events: list[dict], stderr: tuple[str, ...], expected: str
) -> None:
    report = _report(tmp_path / "work", events, stderr=stderr)

    assert report["status"] == "failed"
    assert report["error_message"] == expected


@pytest.mark.parametrize("reason", ["budget_exceeded", "cancelled"])
def test_abnormal_agent_end_keeps_exit_attribution(tmp_path: Path, reason: str) -> None:
    report = _report(tmp_path / "work", [_error(_TRANSPORT), _end(_TRANSPORT, reason)])

    assert report["status"] == "failed"
    assert report["error_message"] == "Agent process exited 1"


@pytest.mark.parametrize(
    ("exit_code", "status", "expected"),
    [
        (2, "failed", "Agent process exited 2"),
        (124, "failed", "Agent process timed out"),
        (130, "cancelled", "Agent Worker is shutting down"),
    ],
)
def test_other_exit_codes_keep_their_attribution(
    tmp_path: Path, exit_code: int, status: str, expected: str
) -> None:
    report = _report(
        tmp_path / "work",
        [_error(_SENSITIVE), _end(_SENSITIVE)],
        exit_code=exit_code,
    )

    assert report["status"] == status
    assert report["error_message"] == expected


@pytest.mark.parametrize("end", [None, {"type": "agent_end", "error": "different"}])
def test_provider_auth_signature_does_not_require_agent_end_confirmation(
    tmp_path: Path, end: dict | None
) -> None:
    message = "provider call failed: HTTP 401: Unauthorized"
    events = [_error(message), *([] if end is None else [end])]

    report = _report(tmp_path / "work", events)

    assert report["status"] == "failed"
    assert report["error_message"] == message


def test_terminal_error_uses_redacted_scan_result_not_raw_agent_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "sk-live-supersecretgatewaytoken123"
    monkeypatch.setenv("LLM_GATEWAY_TOKEN", secret)
    message = f"provider call failed: upstream echoed credential {secret}"

    report = _report(tmp_path / "work", [_error(message), _end(message)])

    assert report["status"] == "failed"
    assert report["error_message"] == "provider call failed: upstream echoed credential ***"
    assert secret not in report["error_message"]


def test_terminal_error_consistency_handles_long_text(tmp_path: Path) -> None:
    message = f"provider call failed (transient): transport error: {'x' * 5000}"

    report = _report(tmp_path / "work", [_error(message), _end(message)])

    assert report["status"] == "failed"
    assert report["error_message"] == message


def test_direct_upload_spool_recovery_reuses_online_terminal_attribution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from worker.artifact.upload import DirectUploadUnavailable

    attempts = 0

    def recovering_direct(_path: Path, _spec: object, **_kwargs: object) -> dict:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise DirectUploadUnavailable("presigned PUT unavailable")
        return {"storage_key": "jobs-staging/x", "size_bytes": 2, "content_hash": "a" * 64}

    monkeypatch.setattr(upload_queue, "upload_artifact_direct", recovering_direct)
    work_root = tmp_path / "work"
    _execution_dir(work_root)
    run_dir = work_root / "exec-1" / "job" / "runs" / "node_a" / "worker"
    events = [_error(_SENSITIVE), _end(_SENSITIVE)]
    (run_dir / "events.jsonl").write_text(
        "\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8"
    )
    task = _task(work_root, exit_code=1, command=("velites",))
    task.artifact_uploads = {"output.json": {"storage_key": "jobs-staging/x", "url": "http://x"}}
    client = QueueFakeClient()
    client.refresh_artifact_uploads = lambda execution_id, lease_id: (200, task.artifact_uploads)
    queue = _queue(client)
    queue.submit(task)
    queue.shutdown()

    assert client.reports[0]["error_message"] == _SENSITIVE


def test_restore_does_not_confirm_after_trailing_json_was_compressed(tmp_path: Path) -> None:
    first, compressed, restored = _prepare_then_restore(
        tmp_path / "work",
        [
            _error(_TRANSPORT),
            _end(_TRANSPORT),
            {"type": "message_update", "assistantMessageEvent": {"type": "text_delta"}},
        ],
    )

    assert first["error_message"] == "Agent process exited 1"
    assert "message_update" not in compressed
    assert restored["error_message"] == "Agent process exited 1"


def test_restore_does_not_confirm_after_distinct_secrets_are_redacted(tmp_path: Path) -> None:
    assistant_secret = "sk-aaaaaaaaaaaaaaaaaaaa"
    end_secret = "sk-bbbbbbbbbbbbbbbbbbbb"
    assistant = f"provider call failed: credential {assistant_secret}"
    end = f"provider call failed: credential {end_secret}"
    first, compressed, restored = _prepare_then_restore(
        tmp_path / "work", [_error(assistant), _end(end)]
    )

    assert first["error_message"] == "Agent process exited 1"
    assert assistant_secret not in compressed and end_secret not in compressed
    assert compressed.count("credential ***") == 2
    assert restored["error_message"] == "Agent process exited 1"
    for metadata in (first, restored):
        serialized = json.dumps(metadata)
        assert assistant_secret not in serialized
        assert end_secret not in serialized


def test_restore_does_not_reconfirm_non_auth_terminal_error(tmp_path: Path) -> None:
    first, _, restored = _prepare_then_restore(
        tmp_path / "work", [_error(_SENSITIVE), _end(_SENSITIVE)]
    )

    assert first["error_message"] == _SENSITIVE
    assert restored["error_message"] == "Agent process exited 1"


@pytest.mark.parametrize(
    ("exit_code", "message"),
    [
        (0, _SENSITIVE),
        (1, "provider call failed: HTTP 401: Unauthorized"),
    ],
    ids=("exit-zero", "provider-auth"),
)
def test_restore_preserves_exit_zero_and_provider_auth_attribution(
    tmp_path: Path, exit_code: int, message: str
) -> None:
    first, _, restored = _prepare_then_restore(
        tmp_path / "work", [_error(message), _end(message)], exit_code=exit_code
    )

    assert first["error_message"] == message
    assert restored["error_message"] == message


def test_agent_end_message_cannot_confirm_itself(tmp_path: Path) -> None:
    events = [
        _error("assistant-final"),
        {
            "type": "agent_end",
            "message": {
                "role": "assistant",
                "stopReason": "error",
                "errorMessage": "end-only",
            },
            "error": "end-only",
        },
    ]

    report = _report(tmp_path / "work", events)

    assert report["error_message"] == "Agent process exited 1"


def test_last_assistant_error_without_message_clears_earlier_candidate(tmp_path: Path) -> None:
    events = [
        _error("earlier-error"),
        {
            "type": "message_end",
            "message": {"role": "assistant", "stopReason": "error"},
        },
        _end("earlier-error"),
    ]

    report = _report(tmp_path / "work", events)

    assert report["error_message"] == "Agent process exited 1"
