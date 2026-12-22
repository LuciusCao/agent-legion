"""Sensitive exception logs from output-validation and adjacent redaction paths."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from server.app.services.failure_classification import classify_failure
from shared.pi_events_scan import scan_and_compress_pi_events
from shared.redaction import SecretRedactor
from shared.stderr_tail import StderrTail
from tests.workers.upload_queue_testlib import QueueFakeClient, _execution_dir, _queue, _task
from worker import state_evidence
from worker.upload import output_validation_attestation
from worker.upload import prepare as prepare_module
from worker.upload.prepare import prepare_or_failed
from worker.upload.queue import PENDING_FILENAME

pytestmark = pytest.mark.no_db

_PLACEHOLDER = "Agent output validation failed (redaction failed)"
_GUARD_LOG = "Output-validation message guard failed; using the fixed placeholder"


def _assistant() -> dict:
    return {"type": "message_end", "message": {"role": "assistant", "stopReason": "stop"}}


def _validation() -> dict:
    return {
        "type": "outputs_validation",
        "missing": ["alpha", "beta"],
        "mode": "existence",
        "violations": [],
    }


def _seed(work_root: Path) -> None:
    _execution_dir(work_root)
    (work_root / "exec-1" / "job" / "output.json").unlink()
    run_dir = work_root / "exec-1" / "job" / "runs" / "node_a" / "worker"
    events = [_assistant(), _validation(), {"type": "agent_end"}]
    (run_dir / "events.jsonl").write_text(
        "\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8"
    )


def _restore(work_root: Path, task) -> dict:
    (work_root / "exec-1" / PENDING_FILENAME).write_text(
        json.dumps(task.to_json()), encoding="utf-8"
    )
    client = QueueFakeClient()
    queue = _queue(client)
    assert queue.restore(work_root) == 1
    queue.shutdown()
    return client.reports[0]


def _assert_fixed_log(
    caplog: pytest.LogCaptureFixture, message: str, forbidden: tuple[str, ...]
) -> None:
    records = [record for record in caplog.records if message in record.message]
    assert records
    assert all(record.exc_info is None for record in records)
    for text in forbidden:
        assert text not in caplog.text


class _FinalDetailsFailure:
    def __init__(self, delegate: SecretRedactor) -> None:
        self._delegate = delegate
        self.max_chars = delegate.max_chars

    def spans(self, text: str):
        return self._delegate.spans(text)

    def redact(self, text: str) -> str:
        if text == "missing outputs: alpha, beta":
            raise RuntimeError(text)
        return self._delegate.redact(text)

    def redact_json(self, value):
        return self._delegate.redact_json(value)


def test_guard_exception_log_is_fixed_and_secret_free_on_fresh_and_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "alpha, beta"
    monkeypatch.setenv("OUTPUT_VALIDATION_R6_EXCEPTION_TOKEN", secret)
    real_snapshot = prepare_module.secret_snapshot
    monkeypatch.setattr(
        prepare_module,
        "secret_snapshot",
        lambda: _FinalDetailsFailure(real_snapshot()),
    )
    work_root = tmp_path / "work"
    _seed(work_root)
    task = _task(work_root, exit_code=1, command=("velites",))

    with caplog.at_level(logging.ERROR):
        first, _, _ = prepare_or_failed(task)
    assert first["error_message"] == _PLACEHOLDER
    assert classify_failure(first["exit_code"], first["error_message"]) == (
        "unknown",
        "unknown",
    )
    _assert_fixed_log(caplog, _GUARD_LOG, (secret, "missing outputs: alpha, beta", "RuntimeError"))

    caplog.clear()
    with caplog.at_level(logging.ERROR):
        restored = _restore(work_root, task)
    assert restored["error_message"] == _PLACEHOLDER
    assert classify_failure(restored["exit_code"], restored["error_message"]) == (
        "unknown",
        "unknown",
    )
    _assert_fixed_log(caplog, _GUARD_LOG, (secret, "missing outputs: alpha, beta", "RuntimeError"))


def test_attestation_write_failure_log_omits_path_and_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    work_root = tmp_path / "work"
    _seed(work_root)

    def fail_write(_path: Path, _content: str) -> None:
        raise OSError("read-only /sensitive/attestation/path")

    monkeypatch.setattr(output_validation_attestation, "atomic_write", fail_write)
    with caplog.at_level(logging.ERROR):
        metadata, _, _ = prepare_or_failed(_task(work_root, exit_code=1, command=("velites",)))

    assert metadata["error_message"] == "Agent process exited 1"
    _assert_fixed_log(
        caplog,
        "Failed to persist output-validation attestation; using exit",
        ("read-only", "/sensitive/attestation/path", "OSError"),
    )


def test_event_redaction_failure_log_omits_exception_text_and_traceback(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    events = tmp_path / "events.jsonl"
    events.write_text('{"type":"session","sessionId":"s"}\n', encoding="utf-8")

    def fail(_text: str):
        raise RuntimeError("sensitive event redaction exception")

    with caplog.at_level(logging.ERROR):
        scan_and_compress_pi_events(events, redactor=SecretRedactor(fail, 0))

    _assert_fixed_log(
        caplog,
        "Failed to write the redacted event line; dropping it",
        ("sensitive event redaction exception", "RuntimeError"),
    )


def test_model_error_redaction_failure_log_omits_exception_text_and_traceback(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    events = tmp_path / "events.jsonl"
    events.write_text(
        json.dumps(
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "stopReason": "error",
                    "errorMessage": "provider failure raw",
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    def fail(_text: str):
        raise RuntimeError("sensitive model redaction exception")

    with caplog.at_level(logging.ERROR):
        scan_and_compress_pi_events(events, redactor=SecretRedactor(fail, 0))

    _assert_fixed_log(
        caplog,
        "Model-error redaction failed; degrading the attribution",
        ("sensitive model redaction exception", "RuntimeError"),
    )


def test_stderr_span_failure_log_omits_exception_text_and_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tail = StderrTail(0)
    tail.append("raw stderr payload")

    def fail(_text: str):
        raise RuntimeError("sensitive stderr span exception")

    with caplog.at_level(logging.ERROR):
        assert tail.finish(fail) == b""

    _assert_fixed_log(
        caplog,
        "Secret span callback failed; dropping the stderr tail",
        ("sensitive stderr span exception", "RuntimeError"),
    )


def test_stderr_sink_failure_log_omits_path_and_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    events = tmp_path / "events.jsonl"
    events.write_text("raw stderr payload\n", encoding="utf-8")

    def fail_sink(_path: Path, _tail: bytes) -> None:
        raise OSError("/sensitive/stderr/path")

    monkeypatch.setattr("shared.pi_events_scan.persist_stderr_tail", fail_sink)
    with caplog.at_level(logging.ERROR):
        scan_and_compress_pi_events(
            events,
            stderr_sink=tmp_path / "agent-stderr.log",
            redactor=SecretRedactor(lambda _text: [], 0),
        )

    _assert_fixed_log(
        caplog,
        "Failed to persist the stderr tail",
        ("/sensitive/stderr/path", "OSError"),
    )


def test_compress_failure_log_omits_path_and_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    events = tmp_path / "events.jsonl"
    events.write_text('{"type":"session","sessionId":"s"}\n', encoding="utf-8")

    def fail_replace(_src: Path, _dst: Path) -> None:
        raise OSError("/sensitive/compress/path")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with caplog.at_level(logging.ERROR):
        scan_and_compress_pi_events(events)

    _assert_fixed_log(
        caplog,
        "Failed to compress Pi events",
        ("/sensitive/compress/path", "OSError"),
    )


def test_prep_evidence_dump_failure_print_is_fixed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(state_evidence, "_evidence_root", tmp_path / "state")
    monkeypatch.setattr(
        state_evidence,
        "_dump_prep_evidence",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("/sensitive/prep/path")),
    )

    assert (
        state_evidence.dump_prep_evidence(_task(tmp_path / "work"), RuntimeError("ignored")) is None
    )

    output = capsys.readouterr().out
    assert "prep evidence dump failed" in output
    assert "/sensitive/prep/path" not in output
    assert "RuntimeError" not in output
