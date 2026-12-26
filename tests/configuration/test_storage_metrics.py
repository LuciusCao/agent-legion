from __future__ import annotations

from pathlib import Path

import pytest

from server.app.configuration.storage_metrics import StorageMetricsConfig

pytestmark = pytest.mark.no_db


def test_storage_metrics_defaults_observe_without_watermarks(tmp_path: Path) -> None:
    config = StorageMetricsConfig.from_env({}, default_sample_file=tmp_path / "sample.json")
    assert config.sample_file == tmp_path / "sample.json"
    assert config.host_profile == "auto"
    assert config.stale_after_seconds == 120
    assert not config.thresholds_configured


def test_storage_metrics_accepts_complete_thresholds_and_resume_equality(tmp_path: Path) -> None:
    config = StorageMetricsConfig.from_env(
        {
            "AGENT_LEGION_HOST_STORAGE_PROFILE": "docker-desktop",
            "AGENT_LEGION_HOST_STORAGE_SAMPLE_FILE": str(tmp_path / "input.json"),
            "AGENT_LEGION_STORAGE_SAMPLE_STALE_AFTER_SECONDS": "30.5",
            "AGENT_LEGION_STORAGE_WARNING_AVAILABLE_BYTES": "100",
            "AGENT_LEGION_STORAGE_HARD_AVAILABLE_BYTES": "0",
            "AGENT_LEGION_STORAGE_RESUME_AVAILABLE_BYTES": "100",
        },
        default_sample_file=tmp_path / "default.json",
    )
    assert config.host_profile == "docker-desktop"
    assert config.sample_file == tmp_path / "input.json"
    assert config.stale_after_seconds == 30.5
    assert config.thresholds_configured
    assert config.hard_available_bytes == 0
    assert config.resume_available_bytes == 100


@pytest.mark.parametrize(
    "env",
    [
        {"AGENT_LEGION_STORAGE_WARNING_AVAILABLE_BYTES": "100"},
        {
            "AGENT_LEGION_STORAGE_WARNING_AVAILABLE_BYTES": "100",
            "AGENT_LEGION_STORAGE_HARD_AVAILABLE_BYTES": "100",
            "AGENT_LEGION_STORAGE_RESUME_AVAILABLE_BYTES": "120",
        },
        {
            "AGENT_LEGION_STORAGE_WARNING_AVAILABLE_BYTES": "100",
            "AGENT_LEGION_STORAGE_HARD_AVAILABLE_BYTES": "50",
            "AGENT_LEGION_STORAGE_RESUME_AVAILABLE_BYTES": "99",
        },
        {"AGENT_LEGION_STORAGE_SAMPLE_STALE_AFTER_SECONDS": "nan"},
        {"AGENT_LEGION_STORAGE_SAMPLE_STALE_AFTER_SECONDS": "0"},
        {"AGENT_LEGION_HOST_STORAGE_PROFILE": "linux-docker"},
        {"AGENT_LEGION_STORAGE_HARD_AVAILABLE_BYTES": "-1"},
    ],
)
def test_storage_metrics_rejects_invalid_config(tmp_path: Path, env: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        StorageMetricsConfig.from_env(env, default_sample_file=tmp_path / "sample.json")
