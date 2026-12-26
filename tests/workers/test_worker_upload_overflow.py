"""Result-archive finalization size gates (#843/#959)."""

from __future__ import annotations

import tarfile
from pathlib import Path
from typing import Any

from shared.code_contract import RESULT_METADATA_MEMBER
from tests.workers.upload_queue_testlib import QueueFakeClient, _execution_dir, _queue, _task


def _capture_archive(client: QueueFakeClient, captured: dict[str, Any]) -> None:
    original_report = client.report

    def report_and_capture(execution_id: str, lease_id: str, archive: Path) -> tuple[int, bytes]:
        captured["attempts"] = captured.get("attempts", 0) + 1
        captured["archive_size"] = archive.stat().st_size
        captured["archive_bytes"] = archive.read_bytes()
        with tarfile.open(archive) as tar:
            captured["members"] = tar.getnames()
        return original_report(execution_id, lease_id, archive)

    client.report = report_and_capture  # type: ignore[method-assign]


def _read_result_metadata_from_bytes(raw: bytes) -> dict:
    import io
    import json

    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        member = tar.extractfile(RESULT_METADATA_MEMBER)
        assert member is not None
        return json.loads(member.read())


def test_finalize_over_ceiling_fails_honestly(tmp_path: Path, monkeypatch) -> None:
    """A final archive above the Host ceiling becomes a submittable failed result."""
    import os

    from worker.upload import prepare as upload_prepare

    monkeypatch.setattr(upload_prepare, "declared_ceiling_rejection", lambda task, archive: None)
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "output.json").write_bytes(os.urandom(4096))
    client = QueueFakeClient()
    ceiling = 1024
    task = _task(work_root, max_archive_bytes=ceiling)
    captured: dict[str, Any] = {}
    _capture_archive(client, captured)
    queue = _queue(client)
    queue.submit(task)
    queue.shutdown()

    assert len(client.reports) == 1
    report = client.reports[0]
    assert report["status"] == "failed"
    assert "result metadata finalize failed" in report["error_message"]
    assert report["output_artifacts"] == {}
    assert captured["members"] == [RESULT_METADATA_MEMBER]
    assert _read_result_metadata_from_bytes(captured["archive_bytes"])["status"] == "failed"
    assert captured["archive_size"] <= ceiling
    assert len(client.uploads) == 1
    assert not (work_root / "exec-1").exists()


def test_finalize_allows_archive_exactly_at_ceiling(tmp_path: Path) -> None:
    """The strict-greater-than boundary accepts an archive exactly at the ceiling."""
    import shutil

    from worker.upload.prepare import prepare_result
    from worker.upload.result_manifest import embed_result_metadata, finalize_result_metadata

    work_root = tmp_path / "work"
    _execution_dir(work_root)
    task = _task(work_root, max_archive_bytes=64 * 1024 * 1024)
    metadata, body, _outputs = prepare_result(task)
    probe = body.with_name("probe.tar.gz")
    shutil.copy(body, probe)
    embed_result_metadata(probe, metadata)
    ceiling = probe.stat().st_size
    probe.unlink()

    task.max_archive_bytes = ceiling
    final_metadata, final_archive = finalize_result_metadata(task, metadata, body)

    assert final_metadata is metadata
    assert final_archive.stat().st_size == ceiling
    with tarfile.open(final_archive) as tar:
        assert tar.getnames()[0] == RESULT_METADATA_MEMBER


def test_finalize_embed_failure_fails_honestly(tmp_path: Path, monkeypatch) -> None:
    """An I/O failure while finalizing produces one failed report and cleanup."""
    from worker.upload import result_manifest

    def failing_embed(archive: Path, metadata: dict, max_bytes: int = 0) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(result_manifest, "embed_result_metadata", failing_embed)
    work_root = tmp_path / "work"
    _execution_dir(work_root)
    client = QueueFakeClient()
    queue = _queue(client)
    queue.submit(_task(work_root))
    queue.shutdown()

    assert len(client.reports) == 1
    report = client.reports[0]
    assert report["status"] == "failed"
    assert "result metadata finalize failed" in report["error_message"]
    assert report["output_artifacts"] == {}
    assert not (work_root / "exec-1").exists()
