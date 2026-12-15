"""Explicit S3 configuration bypasses temporary container startup."""

from __future__ import annotations

import pytest

from scripts.e2e import _expansion_process


@pytest.mark.no_db
def test_isolated_storage_preserves_explicit_s3_configuration(monkeypatch) -> None:
    monkeypatch.setenv("AGENT_LEGION_S3_BUCKET", "acceptance-existing")

    def fail_if_contacted(*args, **kwargs):
        raise AssertionError("temporary object storage must not be started")

    monkeypatch.setattr(_expansion_process, "ensure_object_storage", fail_if_contacted)

    result = _expansion_process.isolated_storage()

    assert result.env == {}
    assert result.container_name == ""
    assert _expansion_process.os.environ["AGENT_LEGION_S3_BUCKET"] == "acceptance-existing"


@pytest.mark.no_db
def test_isolated_storage_restores_environment_after_temporary_startup(monkeypatch) -> None:
    monkeypatch.delenv("AGENT_LEGION_S3_BUCKET", raising=False)
    seen = []

    def temporary(*args, **kwargs):
        seen.append(_expansion_process.os.environ.get("AGENT_LEGION_S3_BUCKET"))
        return _expansion_process.TemporaryObjectStorage({"AGENT_LEGION_S3_BUCKET": "temporary"})

    monkeypatch.setattr(_expansion_process, "ensure_object_storage", temporary)

    result = _expansion_process.isolated_storage()

    assert seen == [None]
    assert result.env == {"AGENT_LEGION_S3_BUCKET": "temporary"}
    assert _expansion_process.os.environ.get("AGENT_LEGION_S3_BUCKET") is None
