#!/usr/bin/env python3
"""Destroy-after-use SeaweedFS 4.45 small-volume vacuum acceptance; never attaches to an existing stack."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from server.app.storage.host_metrics import collect_host_sample, write_host_sample  # noqa: E402
from server.app.storage.object_writes import put_object_create_only  # noqa: E402

_IMAGE = "chrislusf/seaweedfs:4.45"
_PREFIX = "agent-legion-vacuum-e2e-"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docker-disk-image", type=Path)
    args = parser.parse_args()
    run_id = uuid.uuid4().hex[:12]
    container = f"{_PREFIX}{run_id}"
    bucket = f"vacuum-e2e-{run_id}"
    work_root = ROOT / "data" / "e2e"
    work_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="volume-", dir=work_root) as temporary:
        work = Path(temporary)
        try:
            try:
                summary = _run(container, bucket, work, args.docker_disk_image)
            except Exception as exc:
                print(
                    json.dumps(
                        {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, sort_keys=True
                    )
                )
                return 1
            print(json.dumps({"ok": True, **summary}, sort_keys=True))
            return 0
        finally:
            _stop(container)


def _run(container: str, bucket: str, work: Path, disk_image: Path | None) -> dict:
    if not container.startswith(_PREFIX) or not bucket.startswith("vacuum-e2e-"):
        raise ValueError("isolated identity guard failed")
    data_dir = work / "volume-data"
    data_dir.mkdir()
    _docker(
        "run",
        "--detach",
        "--rm",
        "--name",
        container,
        "--entrypoint",
        "weed",
        "--publish",
        "127.0.0.1::8333",
        "--publish",
        "127.0.0.1::9333",
        "--volume",
        f"{data_dir}:/data",
        _IMAGE,
        "server",
        "-dir=/data",
        "-s3",
        "-s3.port=8333",
        "-master.volumeSizeLimitMB=16",
        "-volume.max=8",
    )
    s3_port = int(_docker("port", container, "8333/tcp").rsplit(":", 1)[1])
    master_port = int(_docker("port", container, "9333/tcp").rsplit(":", 1)[1])
    endpoint = f"http://127.0.0.1:{s3_port}"
    master_url = f"http://127.0.0.1:{master_port}"
    _wait_master(master_url)

    import boto3
    from botocore.config import Config

    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name="us-east-1",
        aws_access_key_id="isolated-e2e",
        aws_secret_access_key="isolated-e2e",
        config=Config(signature_version="s3v4", retries={"max_attempts": 1}),
    )
    _create_bucket(client, bucket)
    expected: dict[str, bytes] = {}
    for index in range(24):
        key = f"payload/{index}"
        payload = hashlib.sha256(f"{bucket}/{index}".encode()).digest() * 512
        put_object_create_only(client, bucket=bucket, key=key, payload=payload)
        expected[key] = payload
    for index in range(0, 12):
        client.delete_object(Bucket=bucket, Key=f"payload/{index}")
        del expected[f"payload/{index}"]
    volume_id = _target_volume_id(master_url, bucket)

    sample_path = work / "host.json"
    sample = collect_host_sample(disk_image=disk_image)
    if not sample.collector_up:
        raise RuntimeError("host sample unavailable")
    write_host_sample(sample_path, sample)
    environment = os.environ.copy()
    environment.update(
        {
            "AGENT_LEGION_S3_BUCKET": bucket,
            "AGENT_LEGION_S3_ENDPOINT": endpoint,
            "AGENT_LEGION_S3_ACCESS_KEY": "isolated-e2e",
            "AGENT_LEGION_S3_SECRET_KEY": "isolated-e2e",
            "AGENT_LEGION_SEAWEED_VACUUM_CONFIRM_ENVIRONMENT": "isolated-e2e",
            "AGENT_LEGION_SEAWEED_VACUUM_CONFIRM_BUCKET": bucket,
            "AGENT_LEGION_SEAWEED_VACUUM_CONFIRM_VOLUME_ID": str(volume_id),
        }
    )
    base_args = [
        sys.executable,
        str(ROOT / "scripts" / "remote" / "seaweedfs_volume_vacuum.py"),
        "--environment",
        "isolated-e2e",
        "--bucket",
        bucket,
        "--volume-id",
        str(volume_id),
        "--container",
        container,
        "--master-url",
        master_url,
        "--host-sample",
        str(sample_path),
        "--inflight-growth-bytes",
        str(1024 * 1024),
        "--safety-reserve-bytes",
        str(1024 * 1024),
        "--lock-file",
        str(work / "maintenance.lock"),
    ]

    before_revision = _target(master_url, bucket, volume_id)["CompactRevision"]
    preflight = _cli(base_args, environment)
    assert preflight["ok"] and preflight["mode"] == "preflight"
    assert _target(master_url, bucket, volume_id)["CompactRevision"] == before_revision

    shortage_args = base_args.copy()
    shortage_args[shortage_args.index(str(1024 * 1024))] = str(10**18)
    shortage = _cli([*shortage_args, "--apply"], environment, expected=1)
    assert not shortage["ok"]
    assert _target(master_url, bucket, volume_id)["CompactRevision"] == before_revision

    temporary = data_dir / f"{bucket}_{volume_id}.cpd"
    temporary.touch()
    existing = _cli(base_args, environment, expected=1)
    assert not existing["ok"]
    temporary.unlink()

    stop_writes = threading.Event()
    write_errors: list[Exception] = []
    written: dict[str, bytes] = {}

    def writer() -> None:
        try:
            for index in range(20):
                if stop_writes.is_set():
                    return
                key = f"concurrent/{index}"
                payload = hashlib.sha256(key.encode()).digest() * 256
                put_object_create_only(client, bucket=bucket, key=key, payload=payload)
                written[key] = payload
        except Exception as exc:
            write_errors.append(exc)

    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    applied = _cli([*base_args, "--apply"], environment)
    stop_writes.set()
    thread.join(timeout=30)
    assert not thread.is_alive() and not write_errors
    assert applied["ok"], applied
    assert applied["after"]["target"]["compact_revision"] == before_revision + 1
    assert applied["host_apfs_reclaimed"] == "not_evaluated"
    expected.update(written)
    for key, payload in expected.items():
        assert client.get_object(Bucket=bucket, Key=key)["Body"].read() == payload
    assert (
        client.list_objects_v2(Bucket=bucket, Prefix=".agent-legion-maintenance/").get(
            "KeyCount", 0
        )
        == 0
    )
    return {
        "volume_size_limit_mb": 16,
        "compact_revision_before": before_revision,
        "compact_revision_after": before_revision + 1,
        "verified_objects": len(expected),
        "concurrent_objects": len(written),
        "preflight_zero_write": True,
        "shortage_zero_vacuum": True,
        "existing_vacuum_rejected": True,
    }


def _cli(args: list[str], env: dict[str, str], expected: int = 0) -> dict:
    result = subprocess.run(
        args,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    try:
        payload = json.loads(result.stdout)
    except ValueError:
        raise RuntimeError("vacuum CLI did not return JSON") from None
    if result.returncode != expected:
        raise RuntimeError(f"vacuum CLI exit {result.returncode}: {payload}")
    return payload


def _wait_master(master_url: str) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{master_url}/vol/status", timeout=2) as response:
                if response.status == 200:
                    return
        except (OSError, ValueError):
            time.sleep(0.2)
    raise RuntimeError("isolated master did not become ready")


def _create_bucket(client: object, bucket: str) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            client.create_bucket(Bucket=bucket)
            return
        except Exception:
            time.sleep(0.2)
    raise RuntimeError("isolated S3 endpoint did not become ready")


def _target_volume_id(master_url: str, bucket: str) -> int:
    deadline = time.monotonic() + 30
    candidates: list[dict] = []
    while time.monotonic() < deadline:
        candidates = [item for item in _volumes(master_url) if item.get("Collection") == bucket]
        with_garbage = [item for item in candidates if item.get("DeletedByteCount", 0) > 0]
        if with_garbage:
            selected = max(with_garbage, key=lambda item: (item["DeletedByteCount"], item["Id"]))
            return int(selected["Id"])
        time.sleep(0.2)
    nonempty = [item for item in candidates if item.get("Size", 0) > 8]
    if nonempty:
        return int(max(nonempty, key=lambda item: (item["Size"], item["Id"]))["Id"])
    observed = [
        {
            "Id": item.get("Id"),
            "Collection": item.get("Collection"),
            "Size": item.get("Size"),
            "DeletedByteCount": item.get("DeletedByteCount"),
        }
        for item in _volumes(master_url)
    ]
    raise RuntimeError(f"small volume identity is unavailable or ambiguous: {observed}")


def _target(master_url: str, bucket: str, volume_id: int) -> dict:
    matches = [
        item
        for item in _volumes(master_url)
        if item.get("Collection") == bucket and item.get("Id") == volume_id
    ]
    if len(matches) != 1:
        raise RuntimeError("target identity is ambiguous")
    return matches[0]


def _volumes(master_url: str) -> list[dict]:
    with urllib.request.urlopen(f"{master_url}/vol/status", timeout=3) as response:
        status = json.load(response)
    result: list[dict] = []
    for racks in status.get("Volumes", {}).get("DataCenters", {}).values():
        for nodes in racks.values():
            for volumes in nodes.values():
                result.extend(volumes)
    return result


def _docker(*args: str) -> str:
    result = subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=120, check=False
    )
    if result.returncode != 0:
        raise RuntimeError(f"isolated docker command failed: {args[0]}")
    return result.stdout.strip()


def _stop(container: str) -> None:
    if not container.startswith(_PREFIX):
        return
    try:
        subprocess.run(
            ["docker", "stop", "--time", "5", container],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return


if __name__ == "__main__":
    raise SystemExit(main())
