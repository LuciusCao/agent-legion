#!/usr/bin/env python3
"""Preflight-first, explicitly confirmed vacuum for exactly one SeaweedFS volume ID."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import re
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.remote.seaweedfs_vacuum_docker import DockerSeaweedFS
from server.app.services.seaweedfs_collection import normalize_master_url, resolve_master_url
from server.app.storage.host_metrics import HostSampleError, read_host_sample
from server.app.storage.object_writes import put_object_create_only
from server.app.storage.seaweedfs_vacuum import VolumeVacuum
from server.app.storage.seaweedfs_volume import VacuumError

CONFIRM_ENVIRONMENT = "AGENT_LEGION_SEAWEED_VACUUM_CONFIRM_ENVIRONMENT"
CONFIRM_BUCKET = "AGENT_LEGION_SEAWEED_VACUUM_CONFIRM_BUCKET"
CONFIRM_VOLUME_ID = "AGENT_LEGION_SEAWEED_VACUUM_CONFIRM_VOLUME_ID"
_ENVIRONMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    confirmations = {
        CONFIRM_ENVIRONMENT: os.environ.get(CONFIRM_ENVIRONMENT),
        CONFIRM_BUCKET: os.environ.get(CONFIRM_BUCKET),
        CONFIRM_VOLUME_ID: os.environ.get(CONFIRM_VOLUME_ID),
    }
    mode = "apply" if args.apply else "preflight"
    try:
        _validate_args(args, confirmations)
        from dotenv import load_dotenv

        from server.app.storage import load_s3_settings

        load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False)
        settings = load_s3_settings()
        if settings is None or settings.bucket != args.bucket:
            raise VacuumError("configured S3 bucket does not match the requested collection")
        master_url = args.master_url or resolve_master_url(settings.endpoint_url, os.environ)
        if master_url is None:
            raise VacuumError("SeaweedFS master URL is not configured")
        master_url = normalize_master_url(master_url)
        docker = DockerSeaweedFS(
            container=args.container,
            data_dir=args.data_dir,
            timeout_seconds=args.command_timeout_seconds,
        )
        docker.assert_published_endpoint(9333, master_url)
        docker.assert_published_endpoint(8333, settings.endpoint_url)

        def host_reader() -> int:
            return _fresh_host_available(args.host_sample, args.host_stale_seconds)

        def target_reader():
            return _read_target(master_url, args.bucket, args.volume_id)

        def file_reader():
            return docker.read_state(args.bucket, args.volume_id)

        canary = _LazyCanary(settings)
        vacuum = VolumeVacuum(
            target_reader=target_reader,
            file_reader=file_reader,
            host_available_reader=host_reader,
            inflight_growth_allowance_bytes=args.inflight_growth_bytes,
            safety_reserve_bytes=args.safety_reserve_bytes,
            canary=canary,
            vacuum_command=lambda: docker.vacuum(args.bucket, args.volume_id),
            post_revalidation_timeout_seconds=args.post_revalidation_seconds,
        )
        if not args.apply:
            report = _decorate(vacuum.preflight().to_dict(), args, master_url, mode)
            print(json.dumps(report, sort_keys=True))
            return 0

        vacuum.preflight()
        with _exclusive_lock(args.lock_file):
            result = vacuum.apply()
        report = _decorate(result.to_dict(), args, master_url, mode)
        print(json.dumps(report, sort_keys=True))
        return 0 if result.ok else 1
    except VacuumError as exc:
        return _error(mode, str(exc))
    except (HostSampleError, OSError):
        return _error(mode, "maintenance input could not be read")
    except Exception as exc:
        return _error(mode, f"maintenance failed ({type(exc).__name__})")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", required=True)
    parser.add_argument("--bucket", required=True, help="S3 bucket and SeaweedFS collection")
    parser.add_argument("--volume-id", type=int, action="append", required=True)
    parser.add_argument("--container", required=True)
    parser.add_argument("--master-url")
    parser.add_argument("--data-dir", default="/data")
    parser.add_argument("--host-sample", type=Path, required=True)
    parser.add_argument("--host-stale-seconds", type=float, default=120.0)
    parser.add_argument("--inflight-growth-bytes", type=int, required=True)
    parser.add_argument("--safety-reserve-bytes", type=int, required=True)
    parser.add_argument("--command-timeout-seconds", type=float, default=3600.0)
    parser.add_argument("--post-revalidation-seconds", type=float, default=30.0)
    parser.add_argument(
        "--lock-file", type=Path, default=Path("data/maintenance/seaweedfs-vacuum.lock")
    )
    parser.add_argument("--apply", action="store_true")
    return parser


def _validate_args(args: argparse.Namespace, confirmations: dict[str, str | None]) -> None:
    if len(args.volume_id) != 1 or args.volume_id[0] <= 0:
        raise VacuumError("exactly one positive --volume-id is required")
    args.volume_id = args.volume_id[0]
    if not _ENVIRONMENT.fullmatch(args.environment):
        raise VacuumError("invalid maintenance environment identity")
    if not _BUCKET.fullmatch(args.bucket) or ".." in args.bucket:
        raise VacuumError("invalid bucket identity")
    timing = (args.host_stale_seconds, args.command_timeout_seconds, args.post_revalidation_seconds)
    if not all(math.isfinite(value) for value in timing):
        raise VacuumError("invalid maintenance timing parameters")
    if (
        args.host_stale_seconds <= 0
        or args.command_timeout_seconds <= 0
        or args.post_revalidation_seconds < 0
    ):
        raise VacuumError("invalid maintenance timing parameters")
    if args.inflight_growth_bytes < 0 or args.safety_reserve_bytes <= 0:
        raise VacuumError("inflight growth must be nonnegative and safety reserve positive")
    if args.apply and confirmations != {
        CONFIRM_ENVIRONMENT: args.environment,
        CONFIRM_BUCKET: args.bucket,
        CONFIRM_VOLUME_ID: str(args.volume_id),
    }:
        raise VacuumError(
            "apply requires exact invoking-process environment, bucket and volume confirmations"
        )


def _read_target(master_url: str, collection: str, volume_id: int):
    from server.app.storage.seaweedfs_volume import read_volume_target

    return read_volume_target(master_url, collection, volume_id)


def _fresh_host_available(path: Path, stale_after_seconds: float) -> int:
    if not math.isfinite(stale_after_seconds) or stale_after_seconds <= 0:
        raise VacuumError("fresh host APFS sample is unavailable")
    try:
        sample = read_host_sample(path)
    except (OSError, HostSampleError):
        raise VacuumError("fresh host APFS sample is unavailable") from None
    age = (datetime.now(UTC) - sample.sampled_at).total_seconds()
    if (
        sample.profile != "docker_desktop"
        or not sample.collector_up
        or sample.host_filesystem_available_bytes is None
        or not math.isfinite(age)
        or age < 0
        or age >= stale_after_seconds
    ):
        raise VacuumError("fresh host APFS sample is unavailable")
    return sample.host_filesystem_available_bytes


class _LazyCanary:
    def __init__(self, settings: Any) -> None:
        self._settings = settings
        self._client: Any | None = None

    def __call__(self, phase: str) -> None:
        if self._client is None:
            import boto3
            from botocore.config import Config

            kwargs: dict[str, Any] = {
                "region_name": self._settings.region,
                "config": Config(
                    connect_timeout=10,
                    read_timeout=30,
                    retries={"max_attempts": 1},
                    signature_version="s3v4",
                ),
            }
            if self._settings.endpoint_url:
                kwargs["endpoint_url"] = self._settings.endpoint_url
            if self._settings.access_key:
                kwargs.update(
                    aws_access_key_id=self._settings.access_key,
                    aws_secret_access_key=self._settings.secret_key,
                )
            self._client = boto3.client("s3", **kwargs)
        nonce = uuid.uuid4().hex
        key = f".agent-legion-maintenance/seaweedfs-vacuum/{phase}-{nonce}"
        payload = hashlib.sha256(nonce.encode("ascii")).digest() * 2
        created = False
        cleanup_failed = False
        try:
            put_object_create_only(
                self._client, bucket=self._settings.bucket, key=key, payload=payload
            )
            created = True
            response = self._client.get_object(Bucket=self._settings.bucket, Key=key)
            body = response["Body"]
            try:
                content = body.read(len(payload) + 1)
            finally:
                body.close()
            if content != payload:
                raise ValueError("canary content mismatch")
        except Exception:
            raise VacuumError(f"{phase}-vacuum S3 canary failed") from None
        finally:
            if created:
                try:
                    self._client.delete_object(Bucket=self._settings.bucket, Key=key)
                except Exception:
                    cleanup_failed = True
        if cleanup_failed:
            raise VacuumError(f"{phase}-vacuum S3 canary cleanup failed")


@contextmanager
def _exclusive_lock(path: Path) -> Iterator[None]:
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        raise VacuumError("maintenance lock is unavailable") from None
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise VacuumError("another vacuum maintenance process holds the lock") from None
        yield
    finally:
        os.close(descriptor)


def _decorate(
    report: dict[str, Any], args: argparse.Namespace, master_url: str, mode: str
) -> dict[str, Any]:
    return {
        "ok": True,
        "mode": mode,
        "environment": args.environment,
        "master_url": master_url,
        "container": args.container,
        **report,
    }


def _error(mode: str, message: str) -> int:
    print(json.dumps({"ok": False, "mode": mode, "error": message}, sort_keys=True))
    return 2 if "confirmations" in message else 1


if __name__ == "__main__":
    raise SystemExit(main())
