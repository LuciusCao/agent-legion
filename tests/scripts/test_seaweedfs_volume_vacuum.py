from __future__ import annotations

import fcntl
import io
import ipaddress
import json
import os
import socket
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.remote import seaweedfs_volume_vacuum as cli
from scripts.remote.seaweedfs_vacuum_docker import DockerSeaweedFS
from server.app.storage.host_metrics import HostStorageSample, write_host_sample
from server.app.storage.seaweedfs_vacuum import ShellResult
from server.app.storage.seaweedfs_volume import VacuumError, VolumeFileState

pytestmark = pytest.mark.no_db


def _volume() -> dict:
    return {
        "Id": 7,
        "Collection": "bucket",
        "Size": 1000,
        "DeletedByteCount": 400,
        "CompactRevision": 3,
        "ReadOnly": False,
        "DiskType": "hdd",
        "DiskId": 0,
        "RemoteStorageName": "",
    }


class FakeMaster:
    def __init__(self) -> None:
        self.volumes = [_volume()]
        self.gets = 0
        self.posts: list[str] = []

    def status(self) -> dict:
        return {"Volumes": {"DataCenters": {"dc": {"rack": {"node-a:8080": self.volumes}}}}}


@pytest.fixture
def master_url() -> Iterator[tuple[FakeMaster, str]]:
    master = FakeMaster()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            master.gets += 1
            if self.path != "/vol/status":
                self.send_response(404)
                self.end_headers()
                return
            payload = json.dumps(master.status()).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self) -> None:  # noqa: N802
            master.posts.append(self.path)
            self.send_response(500)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield master, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class FakeDocker:
    def __init__(self, master: FakeMaster) -> None:
        self.master = master
        self.files = VolumeFileState(1000, 40, 100_000)
        self.file_reads = 0
        self.shell_calls: list[tuple[str, int]] = []
        self.bindings: list[tuple[int, str]] = []
        self.binding_error = False

    def assert_published_endpoint(self, container_port: int, endpoint_url: str) -> None:
        self.bindings.append((container_port, endpoint_url))
        if self.binding_error:
            raise VacuumError("cross-container endpoint binding")

    def read_state(self, collection: str, volume_id: int) -> VolumeFileState:
        self.file_reads += 1
        return self.files

    def vacuum(self, collection: str, volume_id: int) -> ShellResult:
        self.shell_calls.append((collection, volume_id))
        self.master.volumes[0]["CompactRevision"] += 1
        self.master.volumes[0]["Size"] += 50
        self.master.volumes[0]["DeletedByteCount"] = 25
        self.files = VolumeFileState(900, 30, 100_100)
        return ShellResult(0, "lock\nvolume.vacuum\nunlock\n")


class FakeCanary:
    instances: list[FakeCanary] = []

    def __init__(self, settings: object) -> None:
        self.calls: list[str] = []
        self.instances.append(self)

    def __call__(self, phase: str) -> None:
        self.calls.append(phase)


@pytest.fixture
def harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, master_url: tuple[FakeMaster, str]
) -> tuple[FakeMaster, FakeDocker, Path]:
    master, _ = master_url
    docker = FakeDocker(master)
    FakeCanary.instances = []
    monkeypatch.setattr(cli, "DockerSeaweedFS", lambda **_: docker)
    monkeypatch.setattr(cli, "_LazyCanary", FakeCanary)
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: False)
    monkeypatch.setenv("AGENT_LEGION_S3_BUCKET", "bucket")
    monkeypatch.setenv("AGENT_LEGION_S3_ENDPOINT", "http://127.0.0.1:8333")
    monkeypatch.delenv(cli.CONFIRM_ENVIRONMENT, raising=False)
    monkeypatch.delenv(cli.CONFIRM_BUCKET, raising=False)
    monkeypatch.delenv(cli.CONFIRM_VOLUME_ID, raising=False)
    sample = tmp_path / "host.json"
    write_host_sample(
        sample,
        HostStorageSample("docker_desktop", True, datetime.now(UTC), 100_000, 2000, 3000),
    )
    return master, docker, sample


def _args(master: str, sample: Path, tmp_path: Path, *, apply: bool = False) -> list[str]:
    result = [
        "--environment",
        "isolated-test",
        "--bucket",
        "bucket",
        "--volume-id",
        "7",
        "--container",
        "one-off-seaweed",
        "--master-url",
        master,
        "--host-sample",
        str(sample),
        "--inflight-growth-bytes",
        "100",
        "--safety-reserve-bytes",
        "1000",
        "--lock-file",
        str(tmp_path / "maintenance.lock"),
        "--post-revalidation-seconds",
        "0",
    ]
    return [*result, "--apply"] if apply else result


def _confirm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(cli.CONFIRM_ENVIRONMENT, "isolated-test")
    monkeypatch.setenv(cli.CONFIRM_BUCKET, "bucket")
    monkeypatch.setenv(cli.CONFIRM_VOLUME_ID, "7")


def test_default_preflight_uses_fake_master_without_any_writes(
    harness: tuple[FakeMaster, FakeDocker, Path],
    master_url: tuple[FakeMaster, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    master, docker, sample = harness
    assert cli.main(_args(master_url[1], sample, tmp_path)) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "preflight"
    assert report["target"]["node"] == "node-a:8080"
    assert report["required_free_bytes"] == 2140
    assert master.gets == 1
    assert master.posts == []
    assert docker.bindings == [(9333, master_url[1]), (8333, "http://127.0.0.1:8333")]
    assert docker.file_reads == 1
    assert docker.shell_calls == []
    assert [call for instance in FakeCanary.instances for call in instance.calls] == []
    assert not (tmp_path / "maintenance.lock").exists()


def test_cross_container_binding_rejects_before_master_or_file_read(
    harness: tuple[FakeMaster, FakeDocker, Path],
    master_url: tuple[FakeMaster, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    master, docker, sample = harness
    docker.binding_error = True
    assert cli.main(_args(master_url[1], sample, tmp_path)) == 1
    assert "cross-container" in json.loads(capsys.readouterr().out)["error"]
    assert master.gets == 0
    assert docker.file_reads == 0
    assert FakeCanary.instances == []


@pytest.mark.parametrize(
    "option", ["--host-stale-seconds", "--command-timeout-seconds", "--post-revalidation-seconds"]
)
@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_nonfinite_cli_timeouts_reject_before_any_read_or_write(
    harness: tuple[FakeMaster, FakeDocker, Path],
    master_url: tuple[FakeMaster, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    option: str,
    value: str,
) -> None:
    master, docker, sample = harness
    assert cli.main([*_args(master_url[1], sample, tmp_path), f"{option}={value}"]) == 1
    assert "timing" in json.loads(capsys.readouterr().out)["error"]
    assert master.gets == 0
    assert docker.file_reads == 0
    assert FakeCanary.instances == []


@pytest.mark.parametrize("stale_after", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_stale_after_never_accepts_thirty_day_old_sample(
    tmp_path: Path, stale_after: float
) -> None:
    sample = tmp_path / "old-host.json"
    write_host_sample(
        sample,
        HostStorageSample(
            "docker_desktop",
            True,
            datetime.now(UTC) - timedelta(days=30),
            100_000,
            2000,
            3000,
        ),
    )
    with pytest.raises(VacuumError, match="fresh host APFS"):
        cli._fresh_host_available(sample, stale_after)


def test_host_shortage_rejects_apply_before_lock_or_canary(
    harness: tuple[FakeMaster, FakeDocker, Path],
    master_url: tuple[FakeMaster, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    master, docker, sample = harness
    write_host_sample(
        sample,
        HostStorageSample("docker_desktop", True, datetime.now(UTC), 100, 2000, 3000),
    )
    _confirm(monkeypatch)
    assert cli.main(_args(master_url[1], sample, tmp_path, apply=True)) == 1
    assert "host APFS" in json.loads(capsys.readouterr().out)["error"]
    assert docker.shell_calls == []
    assert [call for instance in FakeCanary.instances for call in instance.calls] == []
    assert not (tmp_path / "maintenance.lock").exists()
    assert master.posts == []


def test_duplicate_volume_id_stops_before_file_read(
    harness: tuple[FakeMaster, FakeDocker, Path],
    master_url: tuple[FakeMaster, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    master, docker, sample = harness
    master.volumes.append(_volume())
    assert cli.main(_args(master_url[1], sample, tmp_path)) == 1
    assert docker.file_reads == 0
    assert [call for instance in FakeCanary.instances for call in instance.calls] == []


@pytest.mark.parametrize(
    ("environment", "bucket", "volume"),
    [("wrong", "bucket", "7"), ("isolated-test", "wrong", "7"), ("isolated-test", "bucket", "8")],
)
def test_apply_confirmation_is_exact_and_precedes_master_access(
    harness: tuple[FakeMaster, FakeDocker, Path],
    master_url: tuple[FakeMaster, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    environment: str,
    bucket: str,
    volume: str,
) -> None:
    master, docker, sample = harness
    monkeypatch.setenv(cli.CONFIRM_ENVIRONMENT, environment)
    monkeypatch.setenv(cli.CONFIRM_BUCKET, bucket)
    monkeypatch.setenv(cli.CONFIRM_VOLUME_ID, volume)
    assert cli.main(_args(master_url[1], sample, tmp_path, apply=True)) == 2
    assert master.gets == 0
    assert docker.file_reads == 0
    assert FakeCanary.instances == []
    assert not (tmp_path / "maintenance.lock").exists()


def test_dotenv_cannot_supply_apply_confirmation(
    harness: tuple[FakeMaster, FakeDocker, Path],
    master_url: tuple[FakeMaster, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    master, docker, sample = harness

    def poison_dotenv(*args: object, **kwargs: object) -> bool:
        os.environ[cli.CONFIRM_ENVIRONMENT] = "isolated-test"
        os.environ[cli.CONFIRM_BUCKET] = "bucket"
        os.environ[cli.CONFIRM_VOLUME_ID] = "7"
        return True

    monkeypatch.setattr("dotenv.load_dotenv", poison_dotenv)
    assert cli.main(_args(master_url[1], sample, tmp_path, apply=True)) == 2
    assert master.gets == 0
    assert docker.file_reads == 0


def test_apply_serializes_and_revalidates_everything(
    harness: tuple[FakeMaster, FakeDocker, Path],
    master_url: tuple[FakeMaster, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    master, docker, sample = harness
    _confirm(monkeypatch)
    assert cli.main(_args(master_url[1], sample, tmp_path, apply=True)) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["after"]["target"]["compact_revision"] == 4
    assert report["after"]["target"]["size_bytes"] == 1050
    assert report["after"]["target"]["deleted_bytes_estimate"] == 25
    assert report["host_apfs_reclaimed"] == "not_evaluated"
    assert docker.shell_calls == [("bucket", 7)]
    assert [call for instance in FakeCanary.instances for call in instance.calls] == [
        "before",
        "after",
    ]
    assert master.gets == 4
    assert master.posts == []


def test_external_lock_contention_prevents_canary_and_shell(
    harness: tuple[FakeMaster, FakeDocker, Path],
    master_url: tuple[FakeMaster, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, docker, sample = harness
    _confirm(monkeypatch)
    lock = tmp_path / "maintenance.lock"
    descriptor = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert cli.main(_args(master_url[1], sample, tmp_path, apply=True)) == 1
    finally:
        os.close(descriptor)
    assert "holds the lock" in json.loads(capsys.readouterr().out)["error"]
    assert docker.shell_calls == []
    assert [call for instance in FakeCanary.instances for call in instance.calls] == []


def test_shell_error_is_sanitized_and_post_canary_still_runs(
    harness: tuple[FakeMaster, FakeDocker, Path],
    master_url: tuple[FakeMaster, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, docker, sample = harness
    _confirm(monkeypatch)

    def fail_shell(collection: str, volume_id: int) -> ShellResult:
        docker.shell_calls.append((collection, volume_id))
        return ShellResult(0, stderr="error: X-Amz-Signature=do-not-log")

    docker.vacuum = fail_shell  # type: ignore[method-assign]
    assert cli.main(_args(master_url[1], sample, tmp_path, apply=True)) == 1
    output = capsys.readouterr().out
    report = json.loads(output)
    assert not report["ok"]
    assert "X-Amz-Signature" not in output
    assert "do-not-log" not in output
    assert "CompactRevision did not increase exactly once" in report["errors"]
    assert [call for instance in FakeCanary.instances for call in instance.calls] == [
        "before",
        "after",
    ]


def test_docker_adapter_builds_single_id_lock_sequence_and_parses_stat() -> None:
    commands: list[tuple[list[str], str | None]] = []

    def runner(command: list[str], input_text: str | None, timeout: float) -> ShellResult:
        commands.append((command, input_text))
        if "weed" in command:
            return ShellResult(0)
        return ShellResult(
            0,
            "temporary .cpd\ndat 1000\nidx 40\navailable_blocks 20\nfragment_bytes 512\n",
        )

    adapter = DockerSeaweedFS(container="one-off", runner=runner)
    state = adapter.read_state("bucket", 7)
    assert state.actual_dat_bytes == 1000
    assert state.actual_idx_bytes == 40
    assert state.vm_available_bytes == 10240
    assert state.temporary_files == (".cpd",)
    adapter.vacuum("bucket", 7)
    shell_input = commands[-1][1] or ""
    assert shell_input.startswith("lock\nvolume.vacuum -collection=bucket -volumeId=7 ")
    assert shell_input.endswith("\nunlock\n")
    assert shell_input.count("volume.vacuum") == 1
    assert "/vol/vacuum" not in shell_input


@pytest.mark.parametrize("timeout", [float("nan"), float("inf"), float("-inf")])
def test_docker_adapter_rejects_nonfinite_timeout(timeout: float) -> None:
    with pytest.raises(VacuumError, match="timeout"):
        DockerSeaweedFS(container="one-off", timeout_seconds=timeout)


def _stub_resolution(monkeypatch: pytest.MonkeyPatch, addresses: list[str]) -> None:
    def getaddrinfo(host: str, port: int, **kwargs: object) -> list[tuple]:
        records = []
        for value in addresses:
            address = ipaddress.ip_address(value)
            if address.version == 6:
                records.append((socket.AF_INET6, socket.SOCK_STREAM, 6, "", (value, port, 0, 0)))
            else:
                records.append((socket.AF_INET, socket.SOCK_STREAM, 6, "", (value, port)))
        return records

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


def _assert_binding(publication: str, endpoint: str) -> None:
    def runner(command: list[str], input_text: str | None, timeout: float) -> ShellResult:
        return ShellResult(0, publication)

    DockerSeaweedFS(container="one-off", runner=runner).assert_published_endpoint(9333, endpoint)


def test_docker_endpoint_binding_requires_same_container_loopback_publication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def runner(command: list[str], input_text: str | None, timeout: float) -> ShellResult:
        calls.append(command)
        return ShellResult(0, "127.0.0.1:9333\n")

    _stub_resolution(monkeypatch, ["127.0.0.1"])
    adapter = DockerSeaweedFS(container="one-off", runner=runner)
    adapter.assert_published_endpoint(9333, "http://localhost:9333")
    assert calls == [["docker", "port", "one-off", "9333/tcp"]]

    for endpoint in (
        "https://localhost:9333",
        "http://master.example.com:9333",
        "http://127.0.0.1",
        "http://user:secret@127.0.0.1:9333",
        "http://127.0.0.1:9333/private",
        "http://127.0.0.1:64000",
    ):
        with pytest.raises(VacuumError):
            adapter.assert_published_endpoint(9333, endpoint)


@pytest.mark.parametrize(
    ("publication", "endpoint"),
    [
        ("127.0.0.1:9333\n", "http://[::1]:9333"),
        ("[::1]:9333\n", "http://127.0.0.1:9333"),
    ],
)
def test_cross_stack_endpoint_and_publication_are_rejected(publication: str, endpoint: str) -> None:
    with pytest.raises(VacuumError, match="mismatch|literal"):
        _assert_binding(publication, endpoint)


def test_s3_cross_stack_endpoint_is_rejected_before_canary() -> None:
    def runner(command: list[str], input_text: str | None, timeout: float) -> ShellResult:
        assert command[-1] == "8333/tcp"
        return ShellResult(0, "127.0.0.1:8333\n")

    adapter = DockerSeaweedFS(container="one-off", runner=runner)
    with pytest.raises(VacuumError, match="mismatch|literal"):
        adapter.assert_published_endpoint(8333, "http://[::1]:8333")


@pytest.mark.parametrize(
    ("publication", "endpoint"),
    [
        ("127.0.0.1:9333\n", "http://127.0.0.1:9333"),
        ("[::1]:9333\n", "http://[::1]:9333"),
        ("[::1]:9333\n", "http://[0:0:0:0:0:0:0:1]:9333"),
        ("[0:0:0:0:0:0:0:1]:9333\n", "http://[::1]:9333"),
    ],
)
def test_literal_ip_endpoint_requires_matching_normalized_publication(
    publication: str, endpoint: str
) -> None:
    _assert_binding(publication, endpoint)


def test_localhost_dual_stack_rejects_single_stack_publication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_resolution(monkeypatch, ["127.0.0.1", "::1"])
    with pytest.raises(VacuumError, match="dual-stack|mismatch|literal"):
        _assert_binding("127.0.0.1:9333\n", "http://localhost:9333")


def test_localhost_dual_stack_accepts_when_container_publishes_both_stacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_resolution(monkeypatch, ["127.0.0.1", "::1"])
    _assert_binding("127.0.0.1:9333\n[::1]:9333\n", "http://localhost:9333")


@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
def test_localhost_single_stack_resolution_matches_same_publication(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    _stub_resolution(monkeypatch, [address])
    publication = f"[{address}]:9333\n" if address == "::1" else f"{address}:9333\n"
    _assert_binding(publication, "http://localhost:9333")


def test_localhost_resolution_failure_rejects_before_docker_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_resolution(host: str, port: int, **kwargs: object) -> list[tuple]:
        raise socket.gaierror("localhost resolution failed")

    calls: list[list[str]] = []

    def runner(command: list[str], input_text: str | None, timeout: float) -> ShellResult:
        calls.append(command)
        return ShellResult(0, "127.0.0.1:9333\n")

    monkeypatch.setattr(socket, "getaddrinfo", fail_resolution)
    adapter = DockerSeaweedFS(container="one-off", runner=runner)
    with pytest.raises(VacuumError, match="resolution|literal"):
        adapter.assert_published_endpoint(9333, "http://localhost:9333")
    assert calls == []


def test_localhost_resolving_to_non_loopback_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_resolution(monkeypatch, ["192.0.2.1"])
    with pytest.raises(VacuumError, match="loopback|literal"):
        _assert_binding("127.0.0.1:9333\n", "http://localhost:9333")


@pytest.mark.parametrize("publication", ["0.0.0.0:9333\n", "[::]:9333\n"])
def test_wildcard_publication_is_rejected_with_loopback_guidance(publication: str) -> None:
    with pytest.raises(VacuumError, match="wildcard|loopback"):
        _assert_binding(publication, "http://127.0.0.1:9333")


class FakeS3:
    def __init__(self, *, corrupt: bool = False, put_failure: str = "") -> None:
        self.objects: dict[str, bytes] = {}
        self.corrupt = corrupt
        self.put_failure = put_failure
        self.calls: list[str] = []

    def put_object(self, **kwargs: object) -> None:
        self.calls.append("put")
        assert kwargs["IfNoneMatch"] == "*"
        key = str(kwargs["Key"])
        if self.put_failure == "precondition" and key in self.objects:
            raise RuntimeError("PreconditionFailed")
        if self.put_failure == "ack_unknown":
            self.objects[key] = bytes(kwargs["Body"])
            raise RuntimeError("ack outcome unknown")
        self.objects[key] = bytes(kwargs["Body"])

    def get_object(self, **kwargs: object) -> dict:
        self.calls.append("get")
        payload = self.objects[str(kwargs["Key"])]
        return {"Body": io.BytesIO(b"wrong" if self.corrupt else payload)}

    def delete_object(self, **kwargs: object) -> None:
        self.calls.append("delete")
        self.objects.pop(str(kwargs["Key"]), None)


@pytest.mark.parametrize("corrupt", [False, True])
def test_s3_canary_verifies_bytes_and_always_cleans_up(corrupt: bool) -> None:
    settings = type("Settings", (), {"bucket": "bucket"})()
    canary = cli._LazyCanary(settings)
    client = FakeS3(corrupt=corrupt)
    canary._client = client
    if corrupt:
        with pytest.raises(Exception, match="canary failed"):
            canary("before")
    else:
        canary("before")
    assert client.objects == {}
    assert client.calls == ["put", "get", "delete"]


@pytest.mark.parametrize("put_failure", ["precondition", "ack_unknown"])
def test_failed_put_never_deletes_preexisting_or_unacknowledged_object(
    monkeypatch: pytest.MonkeyPatch, put_failure: str
) -> None:
    monkeypatch.setattr(cli.uuid, "uuid4", lambda: SimpleNamespace(hex="fixed"))
    settings = type("Settings", (), {"bucket": "bucket"})()
    canary = cli._LazyCanary(settings)
    client = FakeS3(put_failure=put_failure)
    canary._client = client
    key = ".agent-legion-maintenance/seaweedfs-vacuum/before-fixed"
    original = b"preexisting-object"
    if put_failure == "precondition":
        client.objects[key] = original

    with pytest.raises(VacuumError, match="canary failed"):
        canary("before")

    assert key in client.objects
    if put_failure == "precondition":
        assert client.objects[key] == original
    assert client.calls == ["put"]
