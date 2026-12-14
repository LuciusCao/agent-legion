"""Process and isolated-object-storage helpers for the acceptance environment."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import time
from pathlib import Path

from scripts.e2e._database import db_dsn
from scripts.e2e._s3 import TemporaryObjectStorage, ensure_object_storage
from scripts.e2e.run_browser_smoke import _CMS_ENV_KEYS

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data" / "e2e-run-expansion"


def command_for_pid(pid: int) -> str:
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "command="],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def terminate_group(pid: int, marker: str) -> None:
    command = command_for_pid(pid)
    if not command:
        return
    if marker not in command:
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not command_for_pid(pid):
            return
        time.sleep(0.2)
    with contextlib.suppress(ProcessLookupError):
        os.killpg(pid, signal.SIGKILL)


def stop_processes(runtime: dict) -> None:
    terminate_group(int(runtime.get("frontend_pid", 0)), "preview")
    terminate_group(int(runtime.get("backend_pid", 0)), "scripts.e2e._backend_factory")


def start_process(
    command: list[str], *, cwd: Path, env: dict[str, str], log_path: Path
) -> subprocess.Popen:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("wb") as log:
        return subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )


def backend_env(db_name: str, vault_key: str, storage_env: dict[str, str]) -> dict[str, str]:
    env = dict(os.environ)
    for key in _CMS_ENV_KEYS:
        env[key] = ""
    env["PATH"] = f"{PROJECT_ROOT / 'data' / 'bin'}:{env.get('PATH', '')}"
    env.update(
        {
            "AGENT_LEGION_SKIP_DOTENV": "1",
            "AGENT_LEGION_DATABASE_URL": db_dsn(db_name),
            "AGENT_LEGION_DATA_DIR": str(DATA_DIR),
            "AGENT_LEGION_VAULT_MASTER_KEY": vault_key,
            **storage_env,
        }
    )
    return env


def isolated_storage(*, container_name: str = "", bucket: str = "") -> TemporaryObjectStorage:
    if os.environ.get("AGENT_LEGION_S3_BUCKET", "").strip():
        return TemporaryObjectStorage({})
    keys = (
        "AGENT_LEGION_S3_ENDPOINT",
        "AGENT_LEGION_S3_PUBLIC_ENDPOINT",
        "AGENT_LEGION_S3_BUCKET",
        "AGENT_LEGION_S3_REGION",
        "AGENT_LEGION_S3_ACCESS_KEY",
        "AGENT_LEGION_S3_SECRET_KEY",
    )
    previous = {key: os.environ.get(key) for key in keys}
    for key in keys:
        os.environ.pop(key, None)
    try:
        return ensure_object_storage(
            DATA_DIR,
            PROJECT_ROOT.name,
            container_name=container_name,
            bucket=bucket,
        )
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
