"""Worker 产物对象存储通道（#160 D12）：presigned PUT 直传、tar 不内嵌。

input_artifacts dict 形态下载族（digest 自验 + presigned 失配/失败的
CAS 回落，#876）在 tests/workers/test_artifact_input_downloads.py
（文件体积纪律拆分）。

与 Host 侧 tests/services/test_agent_completion_remote.py、
tests/services/test_agent_artifact_inject.py 互为两端。
"""

from __future__ import annotations

import errno
import gzip
import hashlib
import json
import tarfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, BinaryIO

import pytest
import requests

from shared.code_contract import RESULT_METADATA_MEMBER
from worker.artifact import upload as artifact_upload
from worker.artifact import upload_local
from worker.artifact.upload import (
    DirectUploadError,
    DirectUploadUnavailable,
    upload_artifact_direct,
)
from worker.result_archive import prepare_code_result
from worker.status import ExecutionStatusReporter
from worker.upload import queue as upload_queue
from worker.upload.queue import UploadQueue, UploadTask

pytestmark = pytest.mark.no_db

PAYLOAD = b"artifact-bytes" * 100
HASH = hashlib.sha256(PAYLOAD).hexdigest()
SPEC = {
    "storage_key": "jobs-staging/ws-1/job-1/exec-1/output.json",
    "url": "https://s3.test/put/x?sig=1",
}


@contextmanager
def _short_body_server(failures_before_success: int | None) -> Iterator[tuple[dict[str, Any], str]]:
    state: dict[str, Any] = {"attempts": 0, "received": []}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_PUT(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            state["received"].append(self.rfile.read(length))
            state["attempts"] += 1
            if failures_before_success is None or state["attempts"] <= failures_before_success:
                self.send_response(503)
                self.send_header("Content-Length", "100")
                self.end_headers()
                self.wfile.write(b"x")
                self.wfile.flush()
                self.close_connection = True
                return
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_address[1]}/artifact"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _fake_put(monkeypatch: pytest.MonkeyPatch, statuses: list[int]) -> list[bytes]:
    """替换 artifact_upload._put_stream；返回每次收到的字节流。"""
    received: list[bytes] = []
    remaining = list(statuses)

    def _put(url: str, stream: BinaryIO, size_bytes: int) -> int:
        received.append(stream.read())
        return remaining.pop(0)

    monkeypatch.setattr(artifact_upload, "_put_stream", _put)
    return received


def test_upload_artifact_direct_streams_and_reports_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "output.json"
    path.write_bytes(PAYLOAD)
    received = _fake_put(monkeypatch, [200])

    ref = upload_artifact_direct(path, SPEC)

    assert received == [PAYLOAD]
    assert ref == {
        "storage_key": SPEC["storage_key"],
        "size_bytes": len(PAYLOAD),
        "content_hash": HASH,
    }


def test_upload_artifact_direct_gzip_spec_compresses_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#338：spec storage_key 带 .gz 后缀 → PUT 压缩字节；ref 的 size_bytes
    是压缩后（HEAD 可核验的唯一数字），content_hash 仍是未压缩字节哈希。"""
    path = tmp_path / "output.json"
    path.write_bytes(PAYLOAD)
    received = _fake_put(monkeypatch, [200])
    spec = {**SPEC, "storage_key": SPEC["storage_key"] + ".gz"}

    ref = upload_artifact_direct(path, spec)

    assert len(received) == 1
    assert gzip.decompress(received[0]) == PAYLOAD  # PUT 的是 gzip 流
    assert received[0] != PAYLOAD and len(received[0]) < len(PAYLOAD)
    assert ref == {
        "storage_key": spec["storage_key"],
        "size_bytes": len(received[0]),  # 压缩后字节数
        "content_hash": HASH,  # 未压缩字节哈希，语义不变
    }


def test_upload_artifact_direct_gzip_retries_reuse_compressed_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """gzip 形态重试不再读盘：每次 attempt 复用同一份压缩字节。"""
    path = tmp_path / "output.json"
    path.write_bytes(PAYLOAD)
    monkeypatch.setattr(artifact_upload, "_RETRY_BASE_SECONDS", 0.01)
    received = _fake_put(monkeypatch, [500, 200])
    spec = {**SPEC, "storage_key": SPEC["storage_key"] + ".gz"}

    ref = upload_artifact_direct(path, spec)

    assert len(received) == 2
    assert received[0] == received[1]
    assert ref is not None and ref["content_hash"] == HASH


@pytest.mark.parametrize("status", [400, 401, 403, 404, 412, 413, 416])
def test_upload_artifact_direct_rejected_status_is_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    path = tmp_path / "output.json"
    path.write_bytes(PAYLOAD)
    received = _fake_put(monkeypatch, [status, 200])

    with pytest.raises(DirectUploadError, match=f"HTTP {status}") as excinfo:
        upload_artifact_direct(path, SPEC)
    assert not isinstance(excinfo.value, DirectUploadUnavailable)
    assert len(received) == 1  # 终态 verdict 不重试


@pytest.mark.parametrize("status", [502, 503, 504])
def test_upload_artifact_direct_unavailable_after_bounded_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    path = tmp_path / "output.json"
    path.write_bytes(PAYLOAD)
    monkeypatch.setattr(artifact_upload, "_RETRY_BASE_SECONDS", 0.001)
    received = _fake_put(monkeypatch, [status, status, status])

    with pytest.raises(DirectUploadUnavailable, match=f"HTTP {status}"):
        upload_artifact_direct(path, SPEC)
    assert len(received) == 3


@pytest.mark.parametrize("status", [500, 408, 425, 429])
def test_upload_artifact_direct_non_whitelist_status_only_gets_short_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    path = tmp_path / "output.json"
    path.write_bytes(PAYLOAD)
    monkeypatch.setattr(artifact_upload, "_RETRY_BASE_SECONDS", 0.001)
    received = _fake_put(monkeypatch, [status, status, status])

    with pytest.raises(DirectUploadError, match=f"HTTP {status}") as excinfo:
        upload_artifact_direct(path, SPEC)
    assert not isinstance(excinfo.value, DirectUploadUnavailable)
    assert len(received) == 3


def test_upload_artifact_direct_retries_5xx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "output.json"
    path.write_bytes(PAYLOAD)
    monkeypatch.setattr(artifact_upload, "_RETRY_BASE_SECONDS", 0.01)
    received = _fake_put(monkeypatch, [500, 502, 200])

    ref = upload_artifact_direct(path, SPEC)

    assert len(received) == 3  # 每次重试重新打开流
    assert ref is not None and ref["content_hash"] == HASH


def test_upload_artifact_direct_does_not_reopen_after_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "output.json"
    path.write_bytes(PAYLOAD)
    stop = threading.Event()
    received: list[bytes] = []

    def _put(url: str, stream: BinaryIO, size_bytes: int) -> int:
        received.append(stream.read())
        stop.set()
        return 500

    monkeypatch.setattr(artifact_upload, "_put_stream", _put)
    assert upload_artifact_direct(path, SPEC, stop=stop) is None
    assert received == [PAYLOAD]


def test_upload_artifact_direct_rejects_incomplete_spec(tmp_path: Path) -> None:
    path = tmp_path / "output.json"
    path.write_bytes(PAYLOAD)
    with pytest.raises(DirectUploadError, match="incomplete"):
        upload_artifact_direct(path, {"storage_key": "jobs/ws/job-1/output.json"})


def test_upload_artifact_direct_rejects_non_mapping_spec(tmp_path: Path) -> None:
    path = tmp_path / "output.json"
    path.write_bytes(PAYLOAD)
    with pytest.raises(DirectUploadError, match="unexpected type"):
        upload_artifact_direct(path, "not-a-mapping")  # type: ignore[arg-type]


def test_upload_artifact_direct_error_hides_presigned_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """requests 网络异常的 str(exc) 含完整签名 URL；落库前必须只留类型名。"""
    path = tmp_path / "output.json"
    path.write_bytes(PAYLOAD)
    monkeypatch.setattr(artifact_upload, "_RETRY_BASE_SECONDS", 0.01)

    def _put(url: str, stream: BinaryIO, size_bytes: int) -> int:
        raise requests.ConnectionError(
            "HTTPSConnectionPool(host='s3.test', port=443): Max retries exceeded"
            " with url: /put/x?X-Amz-Credential=AKID&X-Amz-Signature=abc123"
        )

    monkeypatch.setattr(artifact_upload, "_put_stream", _put)
    with pytest.raises(DirectUploadUnavailable) as excinfo:
        upload_artifact_direct(path, dict(SPEC))
    message = str(excinfo.value)
    assert "ConnectionError" in message
    assert "X-Amz-Signature" not in message
    assert "X-Amz-Credential" not in message
    assert "s3.test" not in message


@pytest.mark.parametrize(
    "error",
    [
        requests.ConnectionError("connection refused"),
        requests.ConnectTimeout("connect timed out"),
        requests.ReadTimeout("read timed out"),
        TimeoutError("write timed out"),
    ],
)
def test_upload_artifact_direct_network_unavailable_matrix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    path = tmp_path / "output.json"
    path.write_bytes(PAYLOAD)
    monkeypatch.setattr(artifact_upload, "_RETRY_BASE_SECONDS", 0.001)
    attempts = 0

    def _put(url: str, stream: BinaryIO, size_bytes: int) -> int:
        nonlocal attempts
        attempts += 1
        raise error

    monkeypatch.setattr(artifact_upload, "_put_stream", _put)
    with pytest.raises(DirectUploadUnavailable):
        upload_artifact_direct(path, SPEC)
    assert attempts == 3


def test_upload_direct_chunked_encoding_error_retries_real_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "output.json"
    path.write_bytes(PAYLOAD)
    monkeypatch.setattr(artifact_upload, "_RETRY_BASE_SECONDS", 0.001)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")

    with _short_body_server(1) as (state, url):
        ref = upload_artifact_direct(path, {**SPEC, "url": url})

    assert state["attempts"] == 2
    assert state["received"] == [PAYLOAD, PAYLOAD]
    assert ref is not None
    assert ref["storage_key"] == SPEC["storage_key"]
    assert ref["content_hash"] == HASH


def test_queue_chunked_encoding_error_exhaustion_spools_then_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_root = tmp_path / "work"
    _execution_dir(work_root)
    monkeypatch.setattr(artifact_upload, "_RETRY_BASE_SECONDS", 0.001)
    monkeypatch.setattr(upload_queue, "_RETRY_BASE_SECONDS", 0.001)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    client = QueueFakeClient()
    queue = _queue(client)

    with _short_body_server(3) as (state, url):
        client.refresh_spec = {**SPEC, "url": url}
        queue.submit(
            _task(
                work_root,
                artifact_uploads={"output.json": {**SPEC, "url": url}},
            )
        )
        queue.shutdown()

    assert state["attempts"] == 4
    assert state["received"] == [PAYLOAD, PAYLOAD, PAYLOAD, PAYLOAD]
    assert client.uploads == {}
    assert len(client.reports) == 1
    report = client.reports[0]
    assert report["status"] == "completed"
    assert report["output_artifacts"] == {
        "output.json": {
            "storage_key": SPEC["storage_key"],
            "size_bytes": len(PAYLOAD),
            "content_hash": HASH,
        }
    }
    assert "output.json" not in _archive_members(client, tmp_path)
    assert not (work_root / "exec-1").exists()


class QueueFakeClient:
    def __init__(self) -> None:
        self.reports: list[dict] = []
        self.uploads: dict[str, bytes] = {}

    def upload_artifact(self, path: Path) -> str:
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        self.uploads[digest] = data
        return f"sha256:{digest}"

    def report(self, execution_id: str, lease_id: str, archive: Path) -> tuple[int, bytes]:
        # v2（#843 PR-2）：上报元数据在归档 result.json 成员里——从归档读回。
        with tarfile.open(archive) as tar:
            member = tar.extractfile(RESULT_METADATA_MEMBER)
            assert member is not None, "result archive is missing the result.json member"
            self.reports.append(json.loads(member.read()))
        self._archive = archive.read_bytes()
        return 204, b""

    def heartbeat(self, execution_id: str, lease_id: str) -> tuple[int, list[str]]:
        return 204, []

    def refresh_artifact_uploads(
        self, execution_id: str, lease_id: str
    ) -> tuple[int, dict[str, dict[str, str]]]:
        return 200, {"output.json": dict(getattr(self, "refresh_spec", SPEC))}


def _execution_dir(work_root: Path, execution_id: str = "exec-1") -> Path:
    run_dir = work_root / execution_id / "job" / "runs" / "node_a" / "worker"
    run_dir.mkdir(parents=True)
    (run_dir / "events.jsonl").write_text(
        json.dumps({"type": "message_end", "message": {"role": "assistant"}}) + "\n",
        encoding="utf-8",
    )
    (work_root / execution_id / "job" / "output.json").write_bytes(PAYLOAD)
    return work_root / execution_id


def _task(work_root: Path, **kwargs: Any) -> UploadTask:
    defaults: dict[str, Any] = {
        "execution_id": "exec-1",
        "lease_id": "lease-1",
        "execution_dir": work_root / "exec-1",
        "node_key": "node_a",
        "status_fields": {"job_id": "job-1", "node_key": "node_a"},
        "kind": "process",
        "exit_code": 0,
        "expected_outputs": ("output.json",),
        "command": ("pi",),
    }
    defaults.update(kwargs)
    return UploadTask(**defaults)


def _queue(client: QueueFakeClient) -> UploadQueue:
    return UploadQueue(
        client,
        ExecutionStatusReporter(None),
        max_concurrency=1,
        heartbeat_interval=0.05,
        stop=threading.Event(),
    )


def _archive_members(client: QueueFakeClient, tmp_path: Path) -> set[str]:
    archive = tmp_path / "reported.tar.gz"
    archive.write_bytes(client._archive)
    with tarfile.open(archive, "r:gz") as tar:
        return {member.name for member in tar.getmembers()}


def test_queue_direct_upload_skips_tar_embed_and_cas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_root = tmp_path / "work"
    _execution_dir(work_root)
    received = _fake_put(monkeypatch, [200])
    client = QueueFakeClient()
    queue = _queue(client)

    queue.submit(_task(work_root, artifact_uploads={"output.json": dict(SPEC)}))
    queue.shutdown()

    assert received == [PAYLOAD]
    assert client.uploads == {}  # 旧 CAS 通道未被调用
    assert len(client.reports) == 1
    ref = client.reports[0]["output_artifacts"]["output.json"]
    assert ref == {
        "storage_key": SPEC["storage_key"],
        "size_bytes": len(PAYLOAD),
        "content_hash": HASH,
    }
    members = _archive_members(client, tmp_path)
    assert "output.json" not in members  # 直传通道 tar 不内嵌产物
    assert "runs/node_a/worker/events.jsonl" in members


def test_queue_without_upload_spec_keeps_legacy_channel(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    _execution_dir(work_root)
    client = QueueFakeClient()
    queue = _queue(client)

    queue.submit(_task(work_root))
    queue.shutdown()

    assert len(client.uploads) == 1  # CAS POST 通道
    ref = client.reports[0]["output_artifacts"]["output.json"]
    assert ref == f"sha256:{HASH}"
    members = _archive_members(client, tmp_path)
    assert "output.json" in members  # 旧通道 tar 内嵌产物


def test_queue_unavailable_direct_upload_spools_then_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """白名单存储不可用保留 execution_dir，刷新原规格后恢复直传。"""
    work_root = tmp_path / "work"
    _execution_dir(work_root)
    monkeypatch.setattr(artifact_upload, "_RETRY_BASE_SECONDS", 0.001)
    monkeypatch.setattr(upload_queue, "_RETRY_BASE_SECONDS", 0.001)
    received = _fake_put(monkeypatch, [503, 503, 503, 200])
    client = QueueFakeClient()
    queue = _queue(client)

    queue.submit(_task(work_root, artifact_uploads={"output.json": dict(SPEC)}))
    queue.shutdown()

    assert received == [PAYLOAD] * 4
    assert client.uploads == {}
    report = client.reports[0]
    assert report["status"] == "completed"
    assert report["output_artifacts"]["output.json"] == {
        "storage_key": SPEC["storage_key"],
        "size_bytes": len(PAYLOAD),
        "content_hash": HASH,
    }
    members = _archive_members(client, tmp_path)
    assert "output.json" not in members


@pytest.mark.parametrize("status", [401, 403, 404, 412, 413, 416])
def test_queue_rejected_direct_upload_never_falls_back_to_cas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    work_root = tmp_path / "work"
    _execution_dir(work_root)
    _fake_put(monkeypatch, [status])
    client = QueueFakeClient()
    queue = _queue(client)

    queue.submit(_task(work_root, artifact_uploads={"output.json": dict(SPEC)}))
    queue.shutdown()

    assert client.uploads == {}
    assert len(client.reports) == 1
    report = client.reports[0]
    assert report["status"] == "failed"
    assert f"HTTP {status}" in report["error_message"]
    assert report["output_artifacts"] == {}
    assert "output.json" not in _archive_members(client, tmp_path)


@pytest.mark.parametrize("status", [500, 408, 425, 429])
def test_queue_short_retry_exhaustion_never_falls_back_to_cas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    work_root = tmp_path / "work"
    _execution_dir(work_root)
    monkeypatch.setattr(artifact_upload, "_RETRY_BASE_SECONDS", 0.001)
    received = _fake_put(monkeypatch, [status, status, status])
    client = QueueFakeClient()
    queue = _queue(client)

    queue.submit(_task(work_root, artifact_uploads={"output.json": dict(SPEC)}))
    queue.shutdown()

    assert len(received) == 3
    assert client.uploads == {}
    assert client.reports[0]["status"] == "failed"
    assert f"HTTP {status}" in client.reports[0]["error_message"]


def test_queue_malformed_upload_spec_fails_without_cas(tmp_path: Path) -> None:
    work_root = tmp_path / "work"
    _execution_dir(work_root)
    client = QueueFakeClient()
    queue = _queue(client)

    queue.submit(_task(work_root, artifact_uploads={"output.json": "not-a-mapping"}))
    queue.shutdown()

    assert client.uploads == {}
    report = client.reports[0]
    assert report["status"] == "failed"
    assert "unexpected type" in report["error_message"]
    assert report["output_artifacts"] == {}
    assert "output.json" not in _archive_members(client, tmp_path)


def test_queue_rejected_large_output_skips_embed_fallback_precheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_root = tmp_path / "work"
    execution_dir = _execution_dir(work_root)
    (execution_dir / "job" / "output.json").write_bytes(b"x" * (128 * 1024))
    _fake_put(monkeypatch, [403])
    client = QueueFakeClient()
    queue = _queue(client)

    queue.submit(
        _task(
            work_root,
            artifact_uploads={"output.json": dict(SPEC)},
            max_archive_bytes=1024,
        )
    )
    queue.shutdown()

    assert client.uploads == {}
    report = client.reports[0]
    assert report["status"] == "failed"
    assert "HTTP 403" in report["error_message"]
    assert "archive ceiling" not in report["error_message"]


def _inject_local_fault(monkeypatch: pytest.MonkeyPatch, stage: str, error: OSError) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise error

    if stage == "hash":
        monkeypatch.setattr(upload_local, "sha256_file", fail)
        return
    if stage == "prepare":
        monkeypatch.setattr(upload_local, "prepare_upload", fail)
        return
    if stage == "open":
        monkeypatch.setattr(upload_local, "open_payload", fail)
        return

    class FailingReadStream:
        def __enter__(self) -> FailingReadStream:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self, *args: Any) -> bytes:
            raise error

    monkeypatch.setattr(upload_local, "open_payload", lambda *args: FailingReadStream())


@pytest.mark.parametrize("stage", ["hash", "prepare", "open", "read"])
@pytest.mark.parametrize(
    "error",
    [
        PermissionError(errno.EACCES, "sensitive-local-path"),
        OSError(errno.ENOSPC, "sensitive-local-path"),
    ],
    ids=["eacces", "enospc"],
)
def test_queue_local_file_failures_are_terminal_rejected_without_cas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, error: OSError
) -> None:
    work_root = tmp_path / "work"
    _execution_dir(work_root)
    _inject_local_fault(monkeypatch, stage, error)
    _fake_put(monkeypatch, [200])
    client = QueueFakeClient()
    queue = _queue(client)

    queue.submit(_task(work_root, artifact_uploads={"output.json": dict(SPEC)}))
    queue.shutdown()

    assert client.uploads == {}
    assert len(client.reports) == 1
    report = client.reports[0]
    assert report["status"] == "failed"
    assert type(error).__name__ in report["error_message"]
    assert "sensitive-local-path" not in report["error_message"]
    assert report["output_artifacts"] == {}
    assert not (work_root / "exec-1").exists()


def test_upload_direct_does_not_reclassify_remote_oserror_as_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "output.json"
    path.write_bytes(PAYLOAD)
    remote_error = OSError("socket read failed")

    def _put(url: str, stream: BinaryIO, size_bytes: int) -> int:
        raise remote_error

    monkeypatch.setattr(artifact_upload, "_put_stream", _put)
    with pytest.raises(OSError) as excinfo:
        upload_artifact_direct(path, SPEC)
    assert excinfo.value is remote_error
    assert not isinstance(excinfo.value, DirectUploadError)


def test_prepare_code_result_skips_outputs_on_direct_channel(tmp_path: Path) -> None:
    execution_dir = tmp_path / "exec-1"
    job_dir = execution_dir / "job"
    job_dir.mkdir(parents=True)
    (job_dir / "output.json").write_bytes(PAYLOAD)
    (execution_dir / "node.log").write_text("log", encoding="utf-8")
    base: dict[str, Any] = {
        "execution_id": "exec-1",
        "lease_id": "lease-1",
        "execution_dir": execution_dir,
        "node_key": "node_a",
        "status_fields": {},
        "kind": "process",
        "exec_kind": "code",
        "exit_code": 0,
        "expected_outputs": ("output.json",),
        "code_result": {"status": "completed", "error_message": ""},
    }

    _, archive, _ = prepare_code_result(
        UploadTask(**base, artifact_uploads={"output.json": dict(SPEC)})
    )
    with tarfile.open(archive, "r:gz") as tar:
        members = {member.name for member in tar.getmembers()}
    assert members == {"node.log"}

    _, archive, _ = prepare_code_result(UploadTask(**base))
    with tarfile.open(archive, "r:gz") as tar:
        members = {member.name for member in tar.getmembers()}
    assert members == {"node.log", "output.json"}
