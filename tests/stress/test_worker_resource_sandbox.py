from __future__ import annotations

import io
import json
import subprocess
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from scripts.stress.worker_resource_evidence import require_code_node_result
from scripts.stress.worker_resource_execution import ContractViolationError
from scripts.stress.worker_resource_setuid_evidence import (
    require_host_namespace_profile,
    require_sandbox_ready,
)

pytestmark = pytest.mark.no_db


def _profile() -> dict:
    return {
        "identity": {"uid": 0},
        "status": {
            "Uid": "0\t0\t0\t0",
            "CapEff": f"{(1 << 12) | (1 << 21):016x}",
            "Seccomp": "0",
        },
        "app_armor_current": "unconfined",
        "bwrap": {"mode": "0755", "setuid": False, "smoke": {"returncode": 0, "stderr": ""}},
    }


def test_original_nonroot_setuid_evidence_is_rejected_before_measurement() -> None:
    evidence = _profile()
    evidence["status"].update({"Uid": "1001\t1001\t1001\t1001", "CapEff": "0"})
    evidence["app_armor_current"] = "docker-default (enforce)"
    evidence["bwrap"] = {
        "mode": "4755",
        "setuid": True,
        "smoke": {
            "returncode": 1,
            "stderr": "bwrap: setuid use of bubblewrap is not supported\n",
        },
    }
    with pytest.raises(ContractViolationError, match="before measurement") as error:
        require_host_namespace_profile(evidence)
    message = str(error.value)
    assert "uid must be 0/0" in message
    assert "lacks SYS_ADMIN,NET_ADMIN" in message
    assert "non-setuid (0755)" in message
    assert "setuid use of bubblewrap" in message


def test_root_direct_namespace_profile_requires_real_caps_and_unconfined() -> None:
    require_host_namespace_profile(_profile())
    unavailable = _profile()
    unavailable["app_armor_current"] = "unconfined (inspect verified; attr unavailable)"
    require_host_namespace_profile(unavailable)
    for key, value in (("Seccomp", "2"), ("CapEff", "0")):
        evidence = _profile()
        evidence["status"][key] = value
        with pytest.raises(ContractViolationError, match="profile invalid"):
            require_host_namespace_profile(evidence)


def test_sandbox_preflight_checks_worker_then_actual_host_profile_and_wrapper() -> None:
    calls: list[tuple[str, ...]] = []
    run = SimpleNamespace(args=SimpleNamespace(code_concurrency=0))

    def compose(*arguments: str, **_kwargs: object) -> str:
        calls.append(arguments)
        return json.dumps(_profile()) if "python3" in arguments else ""

    run.compose = compose
    require_sandbox_ready(run)
    worker_wrap = (
        "exec",
        "-T",
        "worker",
        "/app/data/bin/velites",
        "sandbox",
        "wrap",
        "--cwd",
        "/tmp",
        "--",
        "/bin/true",
    )
    host_wrap = (
        "exec",
        "-T",
        "host",
        "/usr/local/bin/velites-sandbox",
        "sandbox",
        "wrap",
        "--cwd",
        "/tmp",
        "--",
        "/bin/true",
    )
    assert calls[0] == worker_wrap
    assert calls[1][:4] == ("exec", "-T", "host", "python3")
    assert calls[1][-2:] == ("/proc", "/usr/local/sbin/bwrap")
    assert calls[2] == host_wrap
    assert calls[3][:5] == ("exec", "-T", "host", "sh", "-c")
    confinement = calls[3][5]
    assert "CapPrm" in confinement and "CapEff" in confinement
    assert "mount -o remount,rw,bind /etc" in confinement
    assert "/etc/sandbox-escape" in confinement
    assert all("--no-sandbox" not in call for call in calls)


def test_sandbox_preflight_wraps_worker_failure_with_environment_attribution() -> None:
    run = SimpleNamespace(args=SimpleNamespace(code_concurrency=1))

    def compose(*arguments: str, **_kwargs: object) -> str:
        raise subprocess.CalledProcessError(1, arguments, stderr="bwrap unavailable")

    run.compose = compose
    with pytest.raises(RuntimeError, match="worker velites sandbox wrap preflight failed"):
        require_sandbox_ready(run)


def test_host_confinement_failure_is_loud_before_measurement() -> None:
    run = SimpleNamespace(args=SimpleNamespace(code_concurrency=0))

    def compose(*arguments: str, **_kwargs: object) -> str:
        if any("sandbox-escape" in argument for argument in arguments):
            raise subprocess.CalledProcessError(1, arguments, stderr="remount succeeded")
        return json.dumps(_profile()) if "python3" in arguments else ""

    run.compose = compose
    with pytest.raises(RuntimeError, match="Host capability/remount preflight failed"):
        require_sandbox_ready(run)


def _code_evidence() -> dict:
    return {
        "job_count": 1,
        "remote_execution_verified": False,
        "direct_upload_verified": False,
        "host_authority_verified": True,
        "execution_identities": [{"kind": "code", "execution_id": "exec1"}],
        "artifacts": [
            {
                "output": "code_output.json",
                "object_verified": True,
                "authority_key": "jobs/resource_code/job1/code_output.json",
            }
        ],
    }


def _code_run(document: dict) -> SimpleNamespace:
    run = SimpleNamespace(args=SimpleNamespace(artifact_chars=3), storage=object())
    run.created = []

    def create(_session: object, scenario: str, iteration: str, job_count: int) -> dict:
        run.created.append((scenario, iteration, job_count))
        return {"expected_job_count": 1}

    run.session = object()
    run._create_run = create
    run._await_run = lambda *_args: _code_evidence()
    run.document = document
    return run


def test_real_code_preflight_reads_and_verifies_result_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _code_run({"marker": "resource-code", "payload": "xxx"})

    @contextmanager
    def content(_storage: object, key: str):
        assert key == "jobs/resource_code/job1/code_output.json"
        yield io.BytesIO(json.dumps(run.document).encode())

    monkeypatch.setattr("scripts.stress.worker_resource_evidence.content_stream", content)
    evidence = require_code_node_result(run, run.session, "cold-1")
    assert run.created == [("code", "cold-1-sandbox-preflight", 1)]
    assert evidence["code_result_verified"] is True
    assert evidence["host_authority_verified"] is True


@pytest.mark.parametrize(
    "document",
    [
        {"marker": "wrong", "payload": "xxx"},
        {"marker": "resource-code", "payload": "wrong"},
        {"marker": "resource-code"},
    ],
)
def test_real_code_preflight_rejects_wrong_result_content(
    document: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _code_run(document)

    @contextmanager
    def content(_storage: object, _key: str):
        yield io.BytesIO(json.dumps(run.document).encode())

    monkeypatch.setattr("scripts.stress.worker_resource_evidence.content_stream", content)
    with pytest.raises(ContractViolationError, match="code-node sandbox preflight failed"):
        require_code_node_result(run, run.session, "cold-1")


def test_real_code_preflight_rejects_missing_verified_output() -> None:
    run = _code_run({"marker": "resource-code", "payload": "xxx"})
    run._await_run = lambda *_args: {**_code_evidence(), "artifacts": []}
    with pytest.raises(ContractViolationError, match="code-node sandbox preflight failed"):
        require_code_node_result(run, run.session, "cold-1")
