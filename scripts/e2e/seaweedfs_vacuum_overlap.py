"""Prove S3 writes overlap an active SeaweedFS vacuum through its .cpd barrier."""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path
from typing import Any

from server.app.storage.object_writes import put_object_create_only


def apply_with_compaction_writes(
    args: list[str],
    env: dict[str, str],
    *,
    root: Path,
    client: Any,
    bucket: str,
    compaction_file: Path,
) -> tuple[dict, dict[str, bytes]]:
    process = subprocess.Popen(
        args,
        cwd=root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    written: dict[str, bytes] = {}
    try:
        _wait_for_compaction(process, compaction_file)
        overlap = False
        for index in range(20):
            if not compaction_file.exists():
                break
            key = f"concurrent/{index}"
            payload = hashlib.sha256(key.encode()).digest() * 256
            put_object_create_only(client, bucket=bucket, key=key, payload=payload)
            written[key] = payload
            if compaction_file.exists():
                overlap = True
                break
        if not overlap:
            raise RuntimeError("write request did not retain the compaction barrier")
        return _wait_cli(process), written
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def _wait_for_compaction(process: subprocess.Popen[str], compaction_file: Path) -> None:
    deadline = time.monotonic() + 60
    while not compaction_file.exists():
        if process.poll() is not None:
            raise RuntimeError("vacuum CLI exited before the compaction barrier")
        if time.monotonic() >= deadline:
            raise RuntimeError("compaction barrier did not appear")
        time.sleep(0.005)


def _wait_cli(process: subprocess.Popen[str]) -> dict:
    try:
        stdout, _ = process.communicate(timeout=180)
    except subprocess.TimeoutExpired:
        raise RuntimeError("vacuum CLI did not finish") from None
    try:
        payload = json.loads(stdout)
    except ValueError:
        raise RuntimeError("vacuum CLI did not return JSON") from None
    if process.returncode != 0:
        raise RuntimeError(f"vacuum CLI failed: {payload}")
    return payload
