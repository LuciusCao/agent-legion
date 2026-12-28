"""The measurement runtime must execute on the Worker's Bookworm baseline."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.no_db

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/worker-resource-measurement.yml"
RELEASE_WORKFLOW = ROOT / ".github/workflows/velites-release.yml"
BUILD_STEP = "Build the external velites runtime on Bookworm"
VERIFY_STEP = "Verify the external runtime in the Bookworm Worker"


def _jobs(path: Path = WORKFLOW) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]


def _step(job: dict, name: str) -> dict:
    return next(step for step in job["steps"] if step.get("name") == name)


def test_external_binary_reuses_the_release_bookworm_build() -> None:
    measure = _jobs()["measure"]
    release = _jobs(RELEASE_WORKFLOW)["build-linux"]
    build = _step(measure, BUILD_STEP)["run"]

    assert release["container"] == "rust:1-bookworm"
    assert release["container"] in build
    assert _step(release, "Build release binary")["run"] in build
    assert "cp /tmp/velites-target/release/velites data/bin/velites" in build
    assert "Swatinem/rust-cache" not in yaml.safe_dump(measure)


def test_bookworm_worker_checks_glibc_and_executes_sandboxed_code() -> None:
    measure = _jobs()["measure"]
    verify = _step(measure, VERIFY_STEP)["run"]

    assert "docker build --target worker --tag agent-legion-worker:measurement ." in verify
    assert "--cap-add SYS_ADMIN" in verify
    assert "--cap-add NET_ADMIN" in verify
    assert "seccomp:unconfined" in verify
    assert '["readelf", "--dyn-syms", "--wide", binary]' in verify
    assert 're.search(r"GLIBC_' in verify
    assert "if max_needed > runtime:" in verify
    assert "/app/data/bin/velites" in verify
    assert "sandbox wrap" in verify
    assert "code-smoke.json" in verify
    assert "bookworm-ok" in verify
    assert "--no-sandbox" not in verify
    assert verify.index("max_needed > runtime") < verify.index("sandbox wrap")


def test_runtime_contract_and_real_code_job_stay_fail_closed() -> None:
    measure = _jobs()["measure"]
    steps = measure["steps"]
    contract = _step(measure, "Check the measurement runtime contract")
    assert contract["run"] == (
        "uv run pytest -q tests/ci/test_worker_resource_measurement_runtime.py"
    )
    assert steps.index(contract) < steps.index(_step(measure, BUILD_STEP))
    assert steps.index(_step(measure, VERIFY_STEP)) < steps.index(
        _step(measure, "Measure the real Worker container")
    )

    workload = (ROOT / "scripts/stress/worker_resource_workload.py").read_text(encoding="utf-8")
    assert workload.index("require_sandbox_ready(self)") < workload.index(
        'result["sandbox_preflight"] = require_code_node_result(self, session, iteration)'
    )
    evidence = (ROOT / "scripts/stress/worker_resource_evidence.py").read_text(encoding="utf-8")
    assert '"code_result_verified": True' in evidence
    assert "code-node sandbox preflight failed before measurement" in evidence
