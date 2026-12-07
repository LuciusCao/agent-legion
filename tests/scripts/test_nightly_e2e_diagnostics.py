"""Nightly browser failures must retain the synthetic real-runtime evidence."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.no_db

ROOT = Path(__file__).resolve().parents[2]


def _nightly_steps() -> list[dict]:
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/nightly-gate.yml").read_text(encoding="utf-8")
    )
    return workflow["jobs"]["nightly-e2e"]["steps"]


def test_multi_browser_results_upload_runs_after_smoke_even_on_failure() -> None:
    steps = _nightly_steps()
    smoke_index = next(
        index for index, step in enumerate(steps) if step.get("name") == "Multi-browser smoke E2E"
    )
    upload_index, upload = next(
        (index, step)
        for index, step in enumerate(steps)
        if step.get("name") == "Upload multi-browser E2E diagnostics"
    )

    assert upload_index > smoke_index
    assert upload["if"] == "always()"
    assert str(upload["uses"]).startswith("actions/upload-artifact@")
    assert upload["with"]["path"] == "frontend/e2e-results/"
    assert upload["with"]["retention-days"] == 14


@pytest.mark.parametrize("log_name", ["backend.log", "frontend-preview.log", "worker.log"])
def test_browser_runner_writes_process_diagnostics_inside_upload_root(log_name: str) -> None:
    runner = (ROOT / "scripts/e2e/run_browser_smoke.py").read_text(encoding="utf-8")

    assert f'RESULTS_DIR / "{log_name}"' in runner
