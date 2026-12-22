"""velites 普通产物校验失败的 Worker 归因、终态门控与脱敏回归（#845）。"""

from __future__ import annotations

import json
import tarfile
from pathlib import Path

import pytest

from server.app.services.failure_classification import classify_failure
from shared.output_truncation import OUTPUT_TRUNCATED_PREFIX
from shared.redaction import SecretRedactor
from tests.helpers.velites_sandbox import velites_binary
from tests.workers.execution_run_testlib import FakeClient, _make_bundle, _manifest, _run
from tests.workers.upload_queue_testlib import QueueFakeClient, _execution_dir, _queue, _task
from worker.upload import prepare as prepare_module
from worker.upload.prepare import prepare_or_failed
from worker.upload.queue import PENDING_FILENAME
from worker.upload.result_metadata import MAX_ERROR_MESSAGE_CHARS

pytestmark = pytest.mark.no_db

_PREFIX = "Agent output validation failed"
_REDACTION_FAILED = "Agent output validation failed (redaction failed)"


def _assistant(stop: str = "stop", error: str | None = None) -> dict:
    message: dict = {"role": "assistant", "stopReason": stop}
    if error is not None:
        message["errorMessage"] = error
    return {"type": "message_end", "message": message}


def _validation(
    *,
    missing: list[str] | None = None,
    mode: str = "existence",
    violations: list[str] | None = None,
) -> dict:
    return {
        "type": "outputs_validation",
        "missing": ["output.json"] if missing is None else missing,
        "mode": mode,
        "violations": [] if violations is None else violations,
    }


def _end(error: str | None = None, reason: str | None = None) -> dict:
    event: dict = {"type": "agent_end"}
    if error is not None:
        event["error"] = error
    if reason is not None:
        event["reason"] = reason
    return event


def _seed(
    work_root: Path,
    events: list[dict],
    *,
    output_state: str = "missing",
    stderr: tuple[str, ...] = (),
) -> None:
    _execution_dir(work_root)
    output = work_root / "exec-1" / "job" / "output.json"
    if output_state in ("missing", "directory"):
        output.unlink()
    if output_state == "directory":
        output.mkdir()
    run_dir = work_root / "exec-1" / "job" / "runs" / "node_a" / "worker"
    lines = [*stderr, *(json.dumps(event) for event in events)]
    (run_dir / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _report(
    work_root: Path,
    events: list[dict],
    *,
    exit_code: int = 1,
    output_state: str = "missing",
    stderr: tuple[str, ...] = (),
    expected_outputs: tuple[str, ...] = ("output.json",),
) -> dict:
    _seed(work_root, events, output_state=output_state, stderr=stderr)
    client = QueueFakeClient()
    queue = _queue(client)
    queue.submit(
        _task(
            work_root,
            exit_code=exit_code,
            command=("velites",),
            expected_outputs=expected_outputs,
        )
    )
    queue.shutdown()
    return client.reports[0]


@pytest.mark.parametrize(
    ("validation", "output_state", "needles"),
    [
        (
            _validation(),
            "missing",
            ("mode=existence", "missing outputs: output.json"),
        ),
        (
            _validation(
                missing=[],
                mode="contract",
                violations=[
                    "output.json: too short: 5 characters after trimming",
                    "output.json: missing required heading `## Summary`",
                ],
            ),
            "present",
            ("mode=contract", "too short", "missing required heading `## Summary`"),
        ),
        (
            _validation(
                mode="contract",
                violations=[
                    "contract parse error: invalid contract structure: files must be a non-empty list"
                ],
            ),
            "missing",
            ("mode=contract", "contract parse error:", "missing outputs: output.json"),
        ),
        (
            _validation(
                missing=[],
                mode="contract",
                violations=["output.json: invalid JSON: expected value at line 1 column 1"],
            ),
            "present",
            ("mode=contract", "output.json: invalid JSON:", "line 1 column 1"),
        ),
        (
            _validation(
                missing=[],
                mode="contract",
                violations=["output.json: failed to read file: Is a directory (os error 21)"],
            ),
            "directory",
            ("mode=contract", "output.json: failed to read file"),
        ),
    ],
    ids=("missing", "content", "contract-parse", "artifact-json-parse", "read"),
)
def test_output_validation_error_families(
    tmp_path: Path, validation: dict, output_state: str, needles: tuple[str, ...]
) -> None:
    report = _report(
        tmp_path / "work",
        [_assistant(), validation, _end()],
        output_state=output_state,
    )

    assert report["status"] == "failed"
    assert report["exit_code"] == 1
    message = report["error_message"]
    assert message.startswith(_PREFIX)
    for needle in needles:
        assert needle in message
    if "contract parse error: invalid contract" in message:
        assert message.index("violations:") < message.index("missing outputs:")


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        ([_assistant(), _validation()], "Agent process exited 1"),
        (
            [_assistant(), _validation(), {"type": "turn_end"}, _end()],
            "Agent process exited 1",
        ),
        (
            [_assistant(), _validation(), _end(), {"type": "session", "sessionId": "later"}],
            "Agent process exited 1",
        ),
        (
            [_assistant(), _validation(), _end(), _assistant()],
            "Agent process exited 1",
        ),
        (
            [_assistant(), _validation(), _end(error="crash")],
            "Agent process exited 1",
        ),
        (
            [_assistant(), _validation(), _end(reason="budget_exceeded")],
            "Agent process exited 1",
        ),
        (
            [_assistant(), _validation(), _end(reason="cancelled")],
            "Agent process exited 1",
        ),
        (
            [_assistant("error", "provider call failed: upstream 500"), _validation(), _end()],
            "Agent process exited 1",
        ),
        (
            [_assistant(), _validation(), _validation(missing=[], violations=[]), _end()],
            "Agent process exited 1",
        ),
    ],
    ids=(
        "agent-end-missing",
        "event-before-end",
        "event-after-end",
        "assistant-after-end",
        "agent-end-error",
        "budget-exceeded",
        "cancelled",
        "assistant-stop-error",
        "later-clean-validation",
    ),
)
def test_output_validation_requires_a_final_confirmed_failure(
    tmp_path: Path, events: list[dict], expected: str
) -> None:
    report = _report(tmp_path / "work", events)

    assert report["status"] == "failed"
    assert report["error_message"] == expected


def test_latest_failed_validation_can_replace_an_earlier_clean_one(tmp_path: Path) -> None:
    report = _report(
        tmp_path / "work",
        [
            _assistant(),
            _validation(missing=[], violations=[]),
            _validation(missing=[], mode="contract", violations=["output.json: invalid JSON: bad"]),
            _end(),
        ],
        output_state="present",
    )

    assert report["error_message"].startswith(_PREFIX)
    assert "output.json: invalid JSON: bad" in report["error_message"]


@pytest.mark.parametrize(
    ("exit_code", "status", "expected"),
    [
        (0, "completed", ""),
        (2, "failed", "Agent process exited 2"),
        (124, "failed", "Agent process timed out"),
        (130, "cancelled", "Agent Worker is shutting down"),
    ],
)
def test_output_validation_does_not_replace_other_exit_attribution(
    tmp_path: Path, exit_code: int, status: str, expected: str
) -> None:
    report = _report(
        tmp_path / "work",
        [_assistant(), _validation(), _end()],
        exit_code=exit_code,
    )

    assert report["status"] == status
    assert report["error_message"] == expected


def test_truncation_outranks_ordinary_output_validation(tmp_path: Path) -> None:
    report = _report(tmp_path / "work", [_assistant("length"), _validation(), _end()])

    assert report["error_message"].startswith(OUTPUT_TRUNCATED_PREFIX)


def test_confirmed_model_error_outranks_ordinary_output_validation(tmp_path: Path) -> None:
    error = "provider call failed: upstream 500 after retries"
    report = _report(
        tmp_path / "work",
        [_assistant("error", error), _validation(), _end(error=error)],
    )

    assert report["error_message"] == error


def test_provider_auth_outranks_ordinary_output_validation(tmp_path: Path) -> None:
    error = "provider call failed: HTTP 401: Unauthorized"
    report = _report(
        tmp_path / "work",
        [_assistant("stop", error), _validation(), _end()],
    )

    assert report["error_message"] == error


def test_validation_outranks_unrelated_stderr_but_keeps_evidence(tmp_path: Path) -> None:
    diagnostic = "velites: unrelated trailing diagnostic"
    report = _report(
        tmp_path / "work",
        [_assistant(), _validation(), _end()],
        stderr=(diagnostic,),
    )

    assert report["error_message"].startswith(_PREFIX)
    assert "missing outputs: output.json" in report["error_message"]
    assert diagnostic not in report["error_message"]
    assert report["agent_stderr_tail"] == diagnostic


def test_contract_violations_survive_a_long_missing_list(tmp_path: Path) -> None:
    report = _report(
        tmp_path / "work",
        [
            _assistant(),
            _validation(
                missing=["m" * 4500],
                mode="contract",
                violations=["contract parse error: bad yaml"],
            ),
            _end(),
        ],
    )

    message = report["error_message"]
    assert len(message) == MAX_ERROR_MESSAGE_CHARS
    assert "contract parse error: bad yaml" in message
    assert message.index("violations:") < message.index("missing outputs:")


def test_validation_error_uses_prepare_snapshot_for_metadata_and_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "ordinary-validation-secret-abcdef123456"
    monkeypatch.setenv("OUTPUT_VALIDATION_TOKEN", secret)
    missing_name = f"{secret}/output.json"
    work_root = tmp_path / "work"
    _seed(
        work_root,
        [
            _assistant(),
            _validation(
                missing=[missing_name],
                mode="contract",
                violations=[f"{missing_name}: required heading echoed {secret}"],
            ),
            _end(),
        ],
    )

    metadata, archive, _ = prepare_or_failed(
        _task(work_root, exit_code=1, command=("velites",), expected_outputs=(missing_name,))
    )

    message = metadata["error_message"]
    assert message.startswith(_PREFIX)
    assert secret not in message
    assert message.count("***") >= 2
    events = (
        work_root / "exec-1" / "job" / "runs" / "node_a" / "worker" / "events.jsonl"
    ).read_text(encoding="utf-8")
    assert secret not in events
    with tarfile.open(archive) as tar:
        archived = b"".join(
            extracted.read()
            for member in tar.getmembers()
            if member.isfile() and (extracted := tar.extractfile(member)) is not None
        )
    assert secret.encode() not in archived


def test_validation_redaction_failure_uses_fixed_placeholder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "validation-redaction-failure-secret"

    def fail_spans(_text: str) -> list[tuple[int, int]]:
        raise RuntimeError("redactor unavailable")

    monkeypatch.setattr(
        prepare_module,
        "secret_snapshot",
        lambda: SecretRedactor(fail_spans, len(secret)),
    )
    report = _report(
        tmp_path / "work",
        [
            _assistant(),
            _validation(missing=[], mode="contract", violations=[f"output.json: {secret}"]),
            _end(),
        ],
        output_state="present",
    )

    assert report["status"] == "failed"
    assert report["error_message"] == _REDACTION_FAILED
    assert secret not in json.dumps(report)


def test_redaction_precedes_the_4000_character_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "Zq9-boundary-secret-abcdefghijkl"
    monkeypatch.setenv("OUTPUT_VALIDATION_TOKEN", secret)
    prefix = "Agent output validation failed (mode=contract); violations: output.json: "
    padding = 3995 - len(prefix)
    violation = f"output.json: {'x' * padding}{secret}{'y' * 100}"

    report = _report(
        tmp_path / "work",
        [_assistant(), _validation(missing=[], mode="contract", violations=[violation]), _end()],
        output_state="present",
    )

    message = report["error_message"]
    assert len(message) == MAX_ERROR_MESSAGE_CHARS
    assert secret not in message
    assert secret[:5] not in message
    assert secret[-5:] not in message
    assert "***" in message


def _restore(work_root: Path, task) -> dict:
    (work_root / "exec-1" / PENDING_FILENAME).write_text(
        json.dumps(task.to_json()), encoding="utf-8"
    )
    client = QueueFakeClient()
    queue = _queue(client)
    assert queue.restore(work_root) == 1
    queue.shutdown()
    return client.reports[0]


def _prepare_then_restore(
    work_root: Path, events: list[dict], *, output_state: str = "missing"
) -> tuple[dict, str, dict]:
    _seed(work_root, events, output_state=output_state)
    task = _task(work_root, exit_code=1, command=("velites",))
    first, _, _ = prepare_or_failed(task)
    events_path = work_root / "exec-1" / "job" / "runs" / "node_a" / "worker" / "events.jsonl"
    compressed = events_path.read_text(encoding="utf-8")
    return first, compressed, _restore(work_root, task)


def test_restore_keeps_direct_output_validation_attribution(tmp_path: Path) -> None:
    first, _, restored = _prepare_then_restore(
        tmp_path / "work", [_assistant(), _validation(), _end()]
    )

    for metadata in (first, restored):
        assert metadata["status"] == "failed"
        assert metadata["error_message"].startswith(_PREFIX)
        assert "missing outputs: output.json" in metadata["error_message"]
        assert classify_failure(metadata["exit_code"], metadata["error_message"]) == (
            "technical",
            "output_missing",
        )


def _assert_redaction_placeholder(
    metadata: dict, secret: str, fragments: tuple[str, ...] = ("alpha", "beta")
) -> None:
    message = metadata["error_message"]
    assert message == _REDACTION_FAILED
    assert secret not in json.dumps(metadata)
    for fragment in fragments:
        assert fragment not in message
    assert classify_failure(metadata["exit_code"], message) == ("unknown", "unknown")


def test_existence_mode_secret_uses_safe_placeholder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OUTPUT_VALIDATION_TOKEN", "existence")
    for index, filename in enumerate(("timed out.json", "database is locked.json")):
        first, _, restored = _prepare_then_restore(
            tmp_path / f"work-{index}",
            [_assistant(), _validation(missing=[filename]), _end()],
        )
        for metadata in (first, restored):
            _assert_redaction_placeholder(metadata, "existence", (filename, "existence"))


def test_contract_mode_secret_uses_safe_placeholder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OUTPUT_VALIDATION_TOKEN", "mode=contract")
    violations = (
        "output.json: required heading `## timed out`",
        "database is locked.json: invalid JSON: expected value",
    )
    for index, violation in enumerate(violations):
        first, _, restored = _prepare_then_restore(
            tmp_path / f"work-{index}",
            [
                _assistant(),
                _validation(missing=[], mode="contract", violations=[violation]),
                _end(),
            ],
            output_state="present",
        )
        for metadata in (first, restored):
            _assert_redaction_placeholder(metadata, "mode=contract", (violation, "mode=contract"))


def _assert_redacted_details(
    metadata: dict, secret: str, expected: tuple[str, str], fragments: tuple[str, ...]
) -> None:
    message = metadata["error_message"]
    assert secret not in json.dumps(metadata)
    for fragment in fragments:
        assert fragment not in message
    assert "***" in message
    assert classify_failure(metadata["exit_code"], message) == expected


def test_secret_composition_boundaries_are_redacted_on_first_scan_and_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cases = [
        ("existence", ["alpha", "beta"], [], "alpha, beta", "missing"),
        ("contract", [], ["alpha", "beta"], "alpha; beta", "present"),
        ("existence", ["alpha"], ["beta"], "alpha; violations: beta", "missing"),
        ("contract", ["beta"], ["alpha"], "alpha; missing outputs: beta", "present"),
    ]
    for index, (mode, missing, violations, secret, output_state) in enumerate(cases):
        monkeypatch.setenv("OUTPUT_VALIDATION_TOKEN", secret)
        first, _, restored = _prepare_then_restore(
            tmp_path / f"work-{index}",
            [
                _assistant(),
                _validation(missing=missing, mode=mode, violations=violations),
                _end(),
            ],
            output_state=output_state,
        )
        expected = (
            ("business", "output_invalid")
            if mode == "contract"
            else ("technical", "output_missing")
        )
        for metadata in (first, restored):
            _assert_redacted_details(metadata, secret, expected, ("alpha", "beta"))


def test_prefix_detail_secret_uses_placeholder_on_first_scan_and_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cases = [
        ("existence", ["alpha"], [], "mode=existence); missing outputs: alpha", "missing"),
        ("contract", [], ["alpha"], "mode=contract); violations: alpha", "present"),
    ]
    for index, (mode, missing, violations, secret, output_state) in enumerate(cases):
        monkeypatch.setenv("OUTPUT_VALIDATION_TOKEN", secret)
        first, _, restored = _prepare_then_restore(
            tmp_path / f"work-{index}",
            [
                _assistant(),
                _validation(missing=missing, mode=mode, violations=violations),
                _end(),
            ],
            output_state=output_state,
        )
        for metadata in (first, restored):
            _assert_redaction_placeholder(metadata, secret)


def test_joined_secret_at_4000_boundary_is_redacted_before_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "Zq9-alpha, beta"
    monkeypatch.setenv("OUTPUT_VALIDATION_TOKEN", secret)
    prefix = "Agent output validation failed (mode=existence); missing outputs: "
    first_item = "x" * (3995 - len(prefix) - len("Zq9-alpha")) + "Zq9-alpha"
    first, _, restored = _prepare_then_restore(
        tmp_path / "work",
        [
            _assistant(),
            _validation(missing=[first_item, "beta", "y" * 100]),
            _end(),
        ],
    )

    for metadata in (first, restored):
        assert len(metadata["error_message"]) == 4000
        _assert_redacted_details(
            metadata, secret, ("technical", "output_missing"), ("Zq9-alpha", "beta")
        )


def test_unknown_mode_does_not_emit_details_on_first_scan_or_restore(tmp_path: Path) -> None:
    first, _, restored = _prepare_then_restore(
        tmp_path / "work",
        [
            _assistant(),
            _validation(mode="contract; missing outputs: forged", violations=["timed out"]),
            _end(),
        ],
        output_state="present",
    )

    for metadata in (first, restored):
        assert metadata["error_message"] == "Agent process exited 1"


def test_restore_accepts_legacy_attestation_with_compressed_mode(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    _seed(work_root, [_assistant(), _validation(), _end()])
    task = _task(work_root, exit_code=1, command=("velites",))
    first, _, _ = prepare_or_failed(task)
    attestation = work_root / "exec-1" / ".output-validation-attestation.json"
    payload = json.loads(attestation.read_text(encoding="utf-8"))
    payload.pop("mode")
    attestation.write_text(json.dumps(payload), encoding="utf-8")

    restored = _restore(work_root, task)

    assert first["error_message"].startswith(_PREFIX)
    assert restored["error_message"].startswith("Agent output validation failed (mode=existence);")


def test_restore_rejects_attested_mode_mismatch(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    _seed(work_root, [_assistant(), _validation(), _end()])
    task = _task(work_root, exit_code=1, command=("velites",))
    first, _, _ = prepare_or_failed(task)
    events = work_root / "exec-1" / "job" / "runs" / "node_a" / "worker" / "events.jsonl"
    updated = []
    for line in events.read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        if event["type"] == "outputs_validation":
            event["mode"] = "contract"
        updated.append(json.dumps(event))
    events.write_text("\n".join(updated) + "\n", encoding="utf-8")

    restored = _restore(work_root, task)

    assert first["error_message"].startswith(_PREFIX)
    assert restored["error_message"] == "Agent process exited 1"


def test_restore_does_not_reconfirm_after_droppable_trailing_json(tmp_path: Path) -> None:
    first, compressed, restored = _prepare_then_restore(
        tmp_path / "work",
        [
            _assistant(),
            _validation(),
            _end(),
            {"type": "message_update", "assistantMessageEvent": {"type": "text_delta"}},
        ],
    )

    assert first["error_message"] == "Agent process exited 1"
    assert "message_update" not in compressed
    assert restored["error_message"] == "Agent process exited 1"


def test_restore_does_not_reconfirm_after_redaction_drops_trailing_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_secret = "restore-collision-secret-a"
    second_secret = "restore-collision-secret-b"
    monkeypatch.setenv("OUTPUT_VALIDATION_TOKEN_A", first_secret)
    monkeypatch.setenv("OUTPUT_VALIDATION_TOKEN_B", second_secret)
    trailing = {
        "type": "session",
        "sessionId": "later",
        f"left-{first_secret}": "a",
        f"left-{second_secret}": "b",
    }
    first, compressed, restored = _prepare_then_restore(
        tmp_path / "work", [_assistant(), _validation(), _end(), trailing]
    )

    assert first["error_message"] == "Agent process exited 1"
    assert '"type":"session"' not in compressed
    assert restored["error_message"] == "Agent process exited 1"


def test_restore_without_scan_attestation_keeps_generic_exit(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    _seed(work_root, [_assistant(), _validation(), _end()])
    task = _task(work_root, exit_code=1, command=("velites",))

    restored = _restore(work_root, task)

    assert restored["error_message"] == "Agent process exited 1"


def test_attestation_write_failure_keeps_generic_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_write(_path: Path, _content: str) -> None:
        raise OSError("read-only execution dir")

    monkeypatch.setattr("worker.upload.output_validation_attestation.atomic_write", fail_write)
    first, _, restored = _prepare_then_restore(
        tmp_path / "work", [_assistant(), _validation(), _end()]
    )

    assert first["error_message"] == "Agent process exited 1"
    assert restored["error_message"] == "Agent process exited 1"


@pytest.fixture(scope="module")
def real_velites_binary() -> Path:
    return velites_binary()


def _run_real_velites(
    tmp_path: Path, binary: Path, responses: list[dict], *, contract: str | None = None
) -> dict:
    fixture = tmp_path / "fixture.json"
    fixture.write_text(json.dumps({"responses": responses}), encoding="utf-8")
    if contract is not None:
        skill = tmp_path / "skill_src"
        skill.mkdir()
        (skill / "contract.yaml").write_text(contract, encoding="utf-8")
    command = [
        str(binary),
        "--mode",
        "json",
        "--provider",
        "stub",
        "--stub-fixture",
        str(fixture),
        "--session-dir",
        "{session_dir}",
        "--no-sandbox",
    ]
    if contract is not None:
        command.extend(("--skill", "{skill_dir}"))
    command.extend(("--require-output", "output.json", "@{prompt_file}"))
    client = FakeClient(_make_bundle(tmp_path, _manifest(command)))
    _run(client, tmp_path / "work")
    assert len(client.reports) == 1
    return client.reports[0]


def test_real_velites_missing_output_through_run_execution(
    tmp_path: Path, real_velites_binary: Path
) -> None:
    report = _run_real_velites(
        tmp_path,
        real_velites_binary,
        [
            {"content": [{"type": "text", "text": "nothing"}]},
            {"content": [{"type": "text", "text": "still nothing"}]},
        ],
    )

    assert report["status"] == "failed"
    assert report["exit_code"] == 1
    assert report["error_message"].startswith(_PREFIX)
    assert "mode=existence" in report["error_message"]
    assert "missing outputs: output.json" in report["error_message"]


def test_real_velites_content_violation_through_run_execution(
    tmp_path: Path, real_velites_binary: Path
) -> None:
    report = _run_real_velites(
        tmp_path,
        real_velites_binary,
        [
            {
                "content": [
                    {
                        "type": "toolCall",
                        "name": "write",
                        "arguments": {"path": "output.json", "content": "short"},
                    }
                ]
            },
            {"content": [{"type": "text", "text": "done"}]},
            {"content": [{"type": "text", "text": "still short"}]},
        ],
        contract=(
            "files:\n"
            "  - path: output.json\n"
            "    format: text\n"
            "    min_chars: 100\n"
            "    required_headings: ['## Summary']\n"
        ),
    )

    assert report["status"] == "failed"
    assert report["exit_code"] == 1
    assert report["error_message"].startswith(_PREFIX)
    assert "mode=contract" in report["error_message"]
    assert "too short" in report["error_message"]
    assert "missing required heading `## Summary`" in report["error_message"]
    assert report["output_artifacts"]
