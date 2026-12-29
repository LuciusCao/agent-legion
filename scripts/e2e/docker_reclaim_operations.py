"""Real Docker Desktop, SeaweedFS and host-filesystem operations for P5 evidence."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from scripts.e2e.docker_desktop_reclaim import (
    RECLAIM_DIGEST,
    RECLAIM_ENTRYPOINT,
    RECLAIM_IMAGE,
    CanaryEvidence,
    FileIdentity,
    GarbageEvidence,
    IsolationEvidence,
    ReclaimError,
    SpaceSample,
)
from scripts.e2e.docker_reclaim_evidence_adapters import (
    _RUN_ID_LABEL,
    assert_container_ownership,
    run_post_reclaim_canary,
)
from scripts.e2e.seaweedfs_volume_vacuum import (
    _cli,
    _create_bucket,
    _target,
    _target_volume_id,
    _wait_master,
)
from server.app.storage.host_metrics import collect_host_sample, write_host_sample
from server.app.storage.object_writes import put_object_create_only

_SEAWEED_IMAGE = "chrislusf/seaweedfs:4.45"
_CONTEXT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class DockerReclaimOperations:
    def __init__(
        self,
        *,
        context: str,
        disk_image: Path,
        protected_socket: Path | None,
        protected_disk_image: Path | None,
        work_root: Path,
        inflight_growth_bytes: int,
        safety_reserve_bytes: int,
        timeout_seconds: float,
        platform_system: str | None = None,
        dedicated_host: bool = False,
    ) -> None:
        if not _CONTEXT.fullmatch(context):
            raise ReclaimError("invalid isolated Docker context identity")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ReclaimError("reclaim command timeout must be finite and positive")
        self._context = context
        if dedicated_host:
            if protected_socket is not None or protected_disk_image is not None:
                raise ReclaimError("choose dedicated-host or both protected identities")
        elif protected_socket is None or protected_disk_image is None:
            raise ReclaimError("same-host evidence requires both protected identities")
        self._disk_image = _absolute_file(disk_image, "Docker.raw")
        self._protected_socket = (
            _absolute_file(protected_socket) if protected_socket is not None else None
        )
        self._protected_disk_image = (
            _absolute_file(protected_disk_image, "Docker.raw")
            if protected_disk_image is not None
            else None
        )
        self._dedicated_host = dedicated_host
        self._work_root = work_root.absolute()
        self._inflight_growth = inflight_growth_bytes
        self._safety_reserve = safety_reserve_bytes
        self._timeout = timeout_seconds
        self._platform_system = platform_system
        self._temporary: tempfile.TemporaryDirectory[str] | None = None
        self._container: str | None = None
        self._run_token: str | None = None
        self._owned_container_id: str | None = None
        self._bucket: str | None = None
        self._client: Any | None = None
        self._settings: Any | None = None
        self._master_url: str | None = None
        self._endpoint: str | None = None
        self._anchor = hashlib.sha256(b"agent-legion-reclaim-anchor").digest() * 1024
        self._garbage: GarbageEvidence | None = None
        self._deleted = False
        self._vacuum_succeeded = False
        self._reclaim_prepared = False
        self._reclaim_attempted = False

    def preflight(self) -> IsolationEvidence:
        if (self._platform_system or sys.platform) != "darwin":
            raise ReclaimError("Docker.raw reclaim evidence requires macOS Docker Desktop")
        socket = _socket_identity(self._candidate_socket())
        protected_socket = (
            _socket_identity(self._protected_socket) if self._protected_socket is not None else None
        )
        raw = _raw_identity(self._disk_image)
        protected_raw = (
            _raw_identity(self._protected_disk_image)
            if self._protected_disk_image is not None
            else None
        )
        info = self._docker_json("info", "--format", "{{json .}}")
        if info.get("OperatingSystem") != "Docker Desktop" or info.get("OSType") != "linux":
            raise ReclaimError("isolated context is not a running Docker Desktop Linux engine")
        manifest = self._docker_json(
            "buildx",
            "imagetools",
            "inspect",
            RECLAIM_IMAGE,
            "--raw",
        )
        platforms = _manifest_platforms(manifest)
        return IsolationEvidence(
            context=self._context,
            socket=socket,
            protected_socket=protected_socket,
            raw=raw,
            protected_raw=protected_raw,
            reclaim_digest=RECLAIM_DIGEST,
            reclaim_platforms=platforms,
            dedicated_host=self._dedicated_host,
        )

    def revalidate(self, expected: IsolationEvidence) -> IsolationEvidence:
        return self.preflight()

    def sample_space(self) -> SpaceSample:
        return read_space_sample(self._disk_image)

    def setup(self) -> None:
        if self._temporary is not None:
            raise ReclaimError("isolated reclaim setup was already attempted")
        try:
            self._temporary = tempfile.TemporaryDirectory(
                prefix="docker-reclaim-", dir=self._work_root
            )
            self._run_token = uuid.uuid4().hex
            run_id = self._run_token[:12]
            self._container = f"agent-legion-reclaim-e2e-{run_id}"
            self._bucket = f"reclaim-e2e-{run_id}"
            container_id = self._docker(
                "run",
                "--detach",
                "--rm",
                "--name",
                self._container,
                "--label",
                f"{_RUN_ID_LABEL}={self._run_token}",
                "--entrypoint",
                "weed",
                "--publish",
                "127.0.0.1::8333",
                "--publish",
                "127.0.0.1::9333",
                _SEAWEED_IMAGE,
                "server",
                "-dir=/data",
                "-s3",
                "-s3.port=8333",
                "-master.volumeSizeLimitMB=16",
                "-volume.max=32",
            )
            assert_container_ownership(
                self._docker_json, container_id, self._container, self._run_token
            )
            self._owned_container_id = container_id
            s3_port = _published_port(self._docker("port", self._container, "8333/tcp"))
            master_port = _published_port(self._docker("port", self._container, "9333/tcp"))
            self._endpoint = f"http://127.0.0.1:{s3_port}"
            self._master_url = f"http://127.0.0.1:{master_port}"
            _wait_master(self._master_url)
            import boto3

            self._client = boto3.client(
                "s3",
                endpoint_url=self._endpoint,
                region_name="us-east-1",
                aws_access_key_id="isolated-e2e",
                aws_secret_access_key="isolated-e2e",
                config=Config(signature_version="s3v4", retries={"max_attempts": 1}),
            )
            _create_bucket(self._client, self._bucket)
            put_object_create_only(
                self._client,
                bucket=self._bucket,
                key="payload/anchor",
                payload=self._anchor,
            )
            self._settings = SimpleNamespace(
                bucket=self._bucket,
                region="us-east-1",
                endpoint_url=self._endpoint,
                access_key="isolated-e2e",
                secret_key="isolated-e2e",
            )
        except (BotoCoreError, ClientError, OSError, RuntimeError, ValueError):
            raise ReclaimError("isolated SeaweedFS setup failed") from None

    def write_garbage(self, byte_count: int) -> GarbageEvidence:
        if self._client is None or self._bucket is None or self._garbage is not None:
            raise ReclaimError("garbage write is outside the isolated setup state")
        keys: list[str] = []
        try:
            remaining = byte_count
            while remaining:
                size = min(1024 * 1024, remaining)
                key = f"garbage/{len(keys):06d}"
                put_object_create_only(
                    self._client,
                    bucket=self._bucket,
                    key=key,
                    payload=_payload(key, size),
                )
                keys.append(key)
                remaining -= size
        except (BotoCoreError, ClientError, RuntimeError, ValueError):
            raise ReclaimError("quantified garbage write failed") from None
        self._garbage = GarbageEvidence(tuple(keys), byte_count)
        return self._garbage

    def delete_garbage(self, garbage: GarbageEvidence) -> tuple[str, ...]:
        if self._garbage is None or garbage != self._garbage or self._deleted:
            raise ReclaimError("garbage delete identity or order is invalid")
        try:
            for key in garbage.keys:
                self._client.delete_object(Bucket=self._bucket, Key=key)
            response = self._client.list_objects_v2(Bucket=self._bucket, Prefix="garbage/")
            if response.get("KeyCount", 0) != 0 or response.get("Contents"):
                raise ReclaimError("deleted garbage objects are still listed")
        except (BotoCoreError, ClientError, RuntimeError, ValueError):
            raise ReclaimError("quantified garbage delete failed") from None
        self._deleted = True
        return garbage.keys

    def vacuum(self) -> dict[str, Any]:
        if not self._deleted or self._vacuum_succeeded or self._temporary is None:
            raise ReclaimError("P4 vacuum is outside the required evidence order")
        try:
            volume_id = _target_volume_id(self._master_url, self._bucket)
            before_revision = _target(self._master_url, self._bucket, volume_id)["CompactRevision"]
            sample_path = Path(self._temporary.name) / "host.json"
            sample = collect_host_sample(disk_image=self._disk_image)
            if not sample.collector_up or not sample.metrics_complete:
                raise ReclaimError("fresh P4 host sample is unavailable")
            write_host_sample(sample_path, sample)
            environment = os.environ.copy()
            environment.pop("DOCKER_HOST", None)
            environment.update(
                {
                    "DOCKER_CONTEXT": self._context,
                    "AGENT_LEGION_S3_BUCKET": self._bucket,
                    "AGENT_LEGION_S3_ENDPOINT": self._endpoint,
                    "AGENT_LEGION_S3_ACCESS_KEY": "isolated-e2e",
                    "AGENT_LEGION_S3_SECRET_KEY": "isolated-e2e",
                    "AGENT_LEGION_SEAWEED_VACUUM_CONFIRM_ENVIRONMENT": "isolated-e2e",
                    "AGENT_LEGION_SEAWEED_VACUUM_CONFIRM_BUCKET": self._bucket,
                    "AGENT_LEGION_SEAWEED_VACUUM_CONFIRM_VOLUME_ID": str(volume_id),
                }
            )
            base_args = [
                sys.executable,
                str(
                    Path(__file__).resolve().parents[2]
                    / "scripts/remote/seaweedfs_volume_vacuum.py"
                ),
                "--environment",
                "isolated-e2e",
                "--bucket",
                self._bucket,
                "--volume-id",
                str(volume_id),
                "--container",
                self._container,
                "--master-url",
                self._master_url,
                "--host-sample",
                str(sample_path),
                "--inflight-growth-bytes",
                str(self._inflight_growth),
                "--safety-reserve-bytes",
                str(self._safety_reserve),
                "--lock-file",
                str(Path(self._temporary.name) / "maintenance.lock"),
            ]
            preflight = _cli(base_args, environment)
            if not preflight.get("ok") or preflight.get("mode") != "preflight":
                raise ReclaimError("P4 preflight failed")
            if (
                _target(self._master_url, self._bucket, volume_id)["CompactRevision"]
                != before_revision
            ):
                raise ReclaimError("P4 preflight changed CompactRevision")
            applied = _cli([*base_args, "--apply"], environment)
        except (OSError, RuntimeError, TypeError, ValueError):
            raise ReclaimError("P4 preflight/apply evidence failed") from None
        self._vacuum_succeeded = True
        return applied

    def prepare_reclaim(self) -> None:
        if not self._vacuum_succeeded or self._reclaim_prepared or self._reclaim_attempted:
            raise ReclaimError("pinned reclaim preparation is outside the required evidence order")
        self._docker("pull", "--platform", "linux/amd64", RECLAIM_IMAGE)
        image = self._docker_json("image", "inspect", RECLAIM_IMAGE, "--format", "{{json .}}")
        _validate_reclaim_image(image)
        self._reclaim_prepared = True

    def reclaim(self) -> None:
        if not self._reclaim_prepared or self._reclaim_attempted:
            raise ReclaimError("pinned reclaim is outside the required evidence order")
        self._reclaim_attempted = True
        image = self._docker_json("image", "inspect", RECLAIM_IMAGE, "--format", "{{json .}}")
        _validate_reclaim_image(image)
        self._docker(
            "run",
            "--rm",
            "--privileged",
            "--pid=host",
            "--platform",
            "linux/amd64",
            RECLAIM_IMAGE,
        )

    def post_reclaim_canary(self) -> CanaryEvidence:
        return run_post_reclaim_canary(
            reclaim_attempted=self._reclaim_attempted,
            client=self._client,
            settings=self._settings,
            bucket=self._bucket,
            anchor=self._anchor,
        )

    def close(self) -> None:
        container_id, temporary = self._owned_container_id, self._temporary
        self._owned_container_id = None
        self._temporary = None
        cleanup_error = False
        try:
            if container_id is not None:
                try:
                    assert_container_ownership(
                        self._docker_json, container_id, self._container, self._run_token
                    )
                    self._docker("stop", "--time", "5", container_id)
                except ReclaimError:
                    cleanup_error = True
        finally:
            if temporary is not None:
                temporary.cleanup()
            self._container = None
            self._run_token = None
        if cleanup_error:
            raise ReclaimError("isolated SeaweedFS cleanup ownership or stop failed")

    def _candidate_socket(self) -> Path:
        endpoint = self._docker(
            "context",
            "inspect",
            self._context,
            "--format",
            "{{.Endpoints.docker.Host}}",
        ).strip()
        parsed = urlparse(endpoint)
        if parsed.scheme != "unix" or not parsed.path or parsed.netloc or parsed.params:
            raise ReclaimError("isolated Docker context does not use an explicit Unix socket")
        return _absolute_file(Path(parsed.path))

    def _docker_json(self, *args: str) -> dict[str, Any]:
        output = self._docker(*args)
        try:
            value = json.loads(output)
        except ValueError:
            raise ReclaimError("Docker returned invalid structured evidence") from None
        if not isinstance(value, dict):
            raise ReclaimError("Docker returned incomplete structured evidence")
        return value

    def _docker(self, *args: str) -> str:
        command = ["docker", "--context", self._context, *args]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ReclaimError("Docker evidence command failed") from None
        if result.returncode != 0:
            raise ReclaimError("Docker evidence command failed")
        return result.stdout.strip()


def read_space_sample(path: Path) -> SpaceSample:
    path = _absolute_file(path, "Docker.raw")
    try:
        metadata = os.lstat(path)
        if not stat.S_ISREG(metadata.st_mode):
            raise ReclaimError("Docker.raw is not a regular file")
        filesystem = os.statvfs(path.parent)
        raw_allocated = _nonnegative(metadata.st_blocks) * 512
        fragment = _nonnegative(filesystem.f_frsize)
        blocks = _nonnegative(filesystem.f_blocks)
        free = _nonnegative(filesystem.f_bfree)
        available = _nonnegative(filesystem.f_bavail)
        if free > blocks or fragment == 0:
            raise ReclaimError("host df evidence is inconsistent")
        return SpaceSample(
            raw=FileIdentity(metadata.st_dev, metadata.st_ino),
            raw_allocated_bytes=raw_allocated,
            host_used_bytes=(blocks - free) * fragment,
            host_available_bytes=available * fragment,
        )
    except (AttributeError, OSError, OverflowError):
        raise ReclaimError("Docker.raw st_blocks or host df evidence is unavailable") from None


def _manifest_platforms(manifest: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    manifests = manifest.get("manifests")
    if not isinstance(manifests, list) or not manifests:
        raise ReclaimError("pinned reclaim platform manifest is missing")
    platforms: set[tuple[str, str]] = set()
    for item in manifests:
        if not isinstance(item, dict) or not isinstance(item.get("platform"), dict):
            raise ReclaimError("pinned reclaim platform entry is invalid")
        platform = item["platform"]
        os_name, architecture = platform.get("os"), platform.get("architecture")
        if not isinstance(os_name, str) or not isinstance(architecture, str):
            raise ReclaimError("pinned reclaim platform entry is incomplete")
        platforms.add((os_name, architecture))
    if platforms != {("linux", "amd64")}:
        raise ReclaimError("pinned reclaim platform set is not exclusively linux/amd64")
    return tuple(sorted(platforms))


def _validate_reclaim_image(image: dict[str, Any]) -> None:
    config = image.get("Config")
    digests = image.get("RepoDigests")
    entrypoint = config.get("Entrypoint") if isinstance(config, dict) else None
    if (
        not isinstance(digests, list)
        or RECLAIM_IMAGE not in digests
        or image.get("Os") != "linux"
        or image.get("Architecture") != "amd64"
        or not isinstance(entrypoint, list)
        or tuple(entrypoint) != RECLAIM_ENTRYPOINT
    ):
        raise ReclaimError("local reclaim image digest/platform/entrypoint proof failed")


def _raw_identity(path: Path) -> FileIdentity:
    try:
        metadata = os.lstat(path)
    except OSError:
        raise ReclaimError("Docker.raw identity is unavailable") from None
    if not stat.S_ISREG(metadata.st_mode):
        raise ReclaimError("Docker.raw identity is not a regular file")
    return FileIdentity(metadata.st_dev, metadata.st_ino)


def _socket_identity(path: Path) -> FileIdentity:
    try:
        metadata = os.stat(path)
    except OSError:
        raise ReclaimError("Docker socket identity is unavailable") from None
    if not stat.S_ISSOCK(metadata.st_mode):
        raise ReclaimError("Docker endpoint is not a Unix socket")
    return FileIdentity(metadata.st_dev, metadata.st_ino)


def _absolute_file(path: Path, expected_name: str | None = None) -> Path:
    if not path.is_absolute() or "\n" in str(path) or "\r" in str(path):
        raise ReclaimError("maintenance paths must be absolute and single-line")
    if expected_name is not None and path.name != expected_name:
        raise ReclaimError("unexpected Docker.raw path identity")
    return path


def _published_port(output: str) -> int:
    try:
        port = int(output.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        raise ReclaimError("isolated loopback port evidence is invalid") from None
    if not output.startswith("127.0.0.1:") or not 0 < port <= 65535:
        raise ReclaimError("isolated loopback port evidence is invalid")
    return port


def _payload(key: str, size: int) -> bytes:
    digest = hashlib.sha256(key.encode("ascii")).digest()
    return (digest * ((size + len(digest) - 1) // len(digest)))[:size]


def _nonnegative(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise ReclaimError("physical space evidence is incomplete")
    return value
