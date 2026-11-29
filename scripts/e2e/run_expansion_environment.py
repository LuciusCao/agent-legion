"""Start, inspect, and clean the isolated #1565 acceptance environment."""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.e2e._database import db_dsn, reset_database  # noqa: E402
from scripts.e2e._expansion_seed import seed_expansion_environment  # noqa: E402
from scripts.e2e._s3 import TemporaryObjectStorage, ensure_object_storage  # noqa: E402
from scripts.e2e._worker import ensure_velites_binary  # noqa: E402
from scripts.e2e.run_browser_smoke import (  # noqa: E402
    _CMS_ENV_KEYS,
    _backend_command,
    _build_frontend,
    _find_free_port,
    _frontend_bundle_fresh,
    _wait_for_http,
)

DATA_DIR = PROJECT_ROOT / "data" / "e2e-run-expansion"
RESULTS_DIR = DATA_DIR / "results"
RUNTIME_PATH = DATA_DIR / "environment.json"
FRONTEND_DIR = PROJECT_ROOT / "frontend"
logger = logging.getLogger(__name__)


def _database_name() -> str:
    slug = re.sub(r"[^a-zA-Z0-9_]", "_", PROJECT_ROOT.name).lower()
    return f"agent_legion_accept_{slug}"


def _read_runtime() -> dict | None:
    if not RUNTIME_PATH.exists():
        return None
    return json.loads(RUNTIME_PATH.read_text(encoding="utf-8"))


def _write_runtime(runtime: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = RUNTIME_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(runtime, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.chmod(0o600)
    temporary.replace(RUNTIME_PATH)


def _print_runtime(runtime: dict) -> None:
    printable = {
        "url": runtime["frontend_url"],
        "backend_url": runtime["backend_url"],
        "admin": runtime["admin"],
        "viewer": runtime["viewer"],
        "workspaces": {
            "source": runtime["seed"]["source_workspace_id"],
            "target": runtime["seed"]["target_workspace_id"],
        },
        "run_id": runtime["seed"]["run_id"],
        "prepared_items": runtime["seed"]["items_total"],
        "runtime_file": str(RUNTIME_PATH),
    }
    print(json.dumps(printable, ensure_ascii=False, indent=2))


def _command_for_pid(pid: int) -> str:
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "command="],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def _terminate_group(pid: int, marker: str) -> None:
    command = _command_for_pid(pid)
    if not command:
        return
    if marker not in command:
        logger.warning("Skip pid %s because its command no longer matches %s", pid, marker)
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not _command_for_pid(pid):
            return
        time.sleep(0.2)
    with contextlib.suppress(ProcessLookupError):
        os.killpg(pid, signal.SIGKILL)


def _stop_processes(runtime: dict) -> None:
    _terminate_group(int(runtime.get("frontend_pid", 0)), "preview")
    _terminate_group(int(runtime.get("backend_pid", 0)), "scripts.e2e._backend_factory")


def _start_process(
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


def _backend_env(db_name: str, vault_key: str, storage_env: dict[str, str]) -> dict[str, str]:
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


def _isolated_storage() -> TemporaryObjectStorage:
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
        return ensure_object_storage(DATA_DIR, PROJECT_ROOT.name)
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _cleanup(runtime: dict | None) -> None:
    if runtime is None:
        print("No initialized expansion environment.")
        return
    _stop_processes(runtime)
    container = str(runtime.get("s3_container", ""))
    if container.startswith("agent-legion-e2e-s3-") and re.fullmatch(r"[a-z0-9-]+", container):
        TemporaryObjectStorage({}, container).close()
    reset_database(str(runtime["database"]))
    if DATA_DIR.exists():
        shutil.rmtree(DATA_DIR)
    print("Expansion environment cleaned.")


def _initialize() -> int:
    existing = _read_runtime()
    if existing and _wait_for_http(f"{existing['backend_url']}/api/health", timeout=1):
        _print_runtime(existing)
        return 0
    if existing:
        _cleanup(existing)

    from cryptography.fernet import Fernet

    db_name = _database_name()
    backend_port = _find_free_port()
    frontend_port = _find_free_port()
    backend_url = f"http://127.0.0.1:{backend_port}"
    frontend_url = f"http://127.0.0.1:{frontend_port}"
    vault_key = Fernet.generate_key().decode("utf-8")
    admin_password = secrets.token_urlsafe(14)
    viewer_password = secrets.token_urlsafe(14)
    backend_pid = 0
    frontend_pid = 0
    storage: TemporaryObjectStorage | None = None
    reset_database(db_name)
    if DATA_DIR.exists():
        shutil.rmtree(DATA_DIR)
    DATA_DIR.mkdir(parents=True)
    RESULTS_DIR.mkdir(parents=True)
    try:
        storage = _isolated_storage()
        ensure_velites_binary()
        if not _frontend_bundle_fresh():
            _build_frontend()
        backend = _start_process(
            _backend_command(backend_port),
            cwd=PROJECT_ROOT,
            env=_backend_env(db_name, vault_key, storage.env),
            log_path=RESULTS_DIR / "backend.log",
        )
        backend_pid = backend.pid
        if not _wait_for_http(f"{backend_url}/api/health"):
            raise RuntimeError(f"Backend failed to start; see {RESULTS_DIR / 'backend.log'}")
        npm = shutil.which("npm")
        if npm is None:
            raise RuntimeError("npm is required for the acceptance frontend")
        frontend = _start_process(
            [npm, "run", "preview", "--", "--port", str(frontend_port), "--strictPort"],
            cwd=FRONTEND_DIR,
            env={**os.environ, "VITE_API_TARGET": backend_url},
            log_path=RESULTS_DIR / "frontend.log",
        )
        frontend_pid = frontend.pid
        if not _wait_for_http(frontend_url):
            raise RuntimeError(f"Frontend failed to start; see {RESULTS_DIR / 'frontend.log'}")
        seed = seed_expansion_environment(
            PROJECT_ROOT,
            backend_url,
            admin_username="accept-admin",
            admin_password=admin_password,
            viewer_username="accept-viewer",
            viewer_password=viewer_password,
        )
        runtime = {
            "database": db_name,
            "backend_url": backend_url,
            "frontend_url": frontend_url,
            "backend_pid": backend_pid,
            "frontend_pid": frontend_pid,
            "s3_container": storage.container_name,
            "admin": {"username": "accept-admin", "password": admin_password},
            "viewer": {"username": "accept-viewer", "password": viewer_password},
            "seed": seed,
        }
        _write_runtime(runtime)
        _print_runtime(runtime)
        return 0
    except BaseException:
        if frontend_pid:
            _terminate_group(frontend_pid, "preview")
        if backend_pid:
            _terminate_group(backend_pid, "scripts.e2e._backend_factory")
        if storage is not None:
            storage.close()
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "status", "cleanup"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.command == "init":
        return _initialize()
    runtime = _read_runtime()
    if args.command == "cleanup":
        _cleanup(runtime)
        return 0
    if runtime is None:
        print("No initialized expansion environment.")
        return 1
    if not _wait_for_http(f"{runtime['backend_url']}/api/health", timeout=1):
        print("Expansion backend is not healthy; run init to recreate the environment.")
        return 2
    _print_runtime(runtime)
    return 0


if __name__ == "__main__":
    sys.exit(main())
