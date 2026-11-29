"""Start, inspect, and clean the isolated #1565 acceptance environment."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import secrets
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.e2e._database import reset_database  # noqa: E402
from scripts.e2e._expansion_editor import ensure_acceptance_editor  # noqa: E402
from scripts.e2e._expansion_process import backend_env as _backend_env  # noqa: E402
from scripts.e2e._expansion_process import (  # noqa: E402
    isolated_storage as _isolated_storage,
)
from scripts.e2e._expansion_process import (  # noqa: E402
    start_process as _start_process,
)
from scripts.e2e._expansion_process import (  # noqa: E402
    stop_processes as _stop_processes,
)
from scripts.e2e._expansion_process import (  # noqa: E402
    terminate_group as _terminate_group,
)
from scripts.e2e._expansion_seed import seed_expansion_environment  # noqa: E402
from scripts.e2e._s3 import TemporaryObjectStorage, ensure_object_storage  # noqa: E402
from scripts.e2e._studio_agent_seed import seed_studio_agent_environment  # noqa: E402
from scripts.e2e._worker import ensure_velites_binary  # noqa: E402
from scripts.e2e.run_browser_smoke import (  # noqa: E402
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
        **({"editor": runtime["editor"]} if runtime.get("editor") else {}),
        "studio": {
            "session_id": runtime["studio"]["session_id"],
            "requests": runtime["studio"]["requests"],
        },
        "workspaces": {
            "source": runtime["seed"]["source_workspace_id"],
            "target": runtime["seed"]["target_workspace_id"],
        },
        "run_id": runtime["seed"]["run_id"],
        "prepared_items": runtime["seed"]["items_total"],
        "runtime_file": str(RUNTIME_PATH),
    }
    print(json.dumps(printable, ensure_ascii=False, indent=2))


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
    editor_password = secrets.token_urlsafe(14)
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
        studio = seed_studio_agent_environment(
            PROJECT_ROOT,
            backend_url,
            seed,
            admin_username="accept-admin",
            admin_password=admin_password,
            editor_username="accept-editor",
            editor_password=editor_password,
        )
        runtime = {
            "database": db_name,
            "backend_url": backend_url,
            "frontend_url": frontend_url,
            "backend_pid": backend_pid,
            "frontend_pid": frontend_pid,
            "s3_container": storage.container_name,
            "storage_env": storage.env,
            "vault_key": vault_key,
            "admin": {"username": "accept-admin", "password": admin_password},
            "viewer": {"username": "accept-viewer", "password": viewer_password},
            "editor": {"username": "accept-editor", "password": editor_password},
            "seed": seed,
            "studio": studio,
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


def _refresh() -> int:
    runtime = _read_runtime()
    if runtime is None:
        print("No initialized expansion environment; run init first.")
        return 1
    from cryptography.fernet import Fernet

    ensure_velites_binary()
    if not _frontend_bundle_fresh():
        _build_frontend()
    _stop_processes(runtime)
    storage: TemporaryObjectStorage | None = None
    storage_env = dict(runtime.get("storage_env") or {})
    if not storage_env:
        container = str(runtime["s3_container"])
        bucket = container.replace("agent-legion-e2e-s3-", "agent-legion-e2e-", 1)
        TemporaryObjectStorage({}, container).close()
        storage = _isolated_storage(container_name=container, bucket=bucket)
        storage_env = storage.env
    vault_key = str(runtime.get("vault_key") or Fernet.generate_key().decode("utf-8"))
    backend_port = int(urlsplit(runtime["backend_url"]).port)
    frontend_port = int(urlsplit(runtime["frontend_url"]).port)
    backend_pid = 0
    frontend_pid = 0
    try:
        backend = _start_process(
            _backend_command(backend_port),
            cwd=PROJECT_ROOT,
            env=_backend_env(str(runtime["database"]), vault_key, storage_env),
            log_path=RESULTS_DIR / "backend.log",
        )
        backend_pid = backend.pid
        if not _wait_for_http(f"{runtime['backend_url']}/api/health"):
            raise RuntimeError(
                f"Refreshed backend failed to start; see {RESULTS_DIR / 'backend.log'}"
            )
        npm = shutil.which("npm")
        if npm is None:
            raise RuntimeError("npm is required for the acceptance frontend")
        frontend = _start_process(
            [npm, "run", "preview", "--", "--port", str(frontend_port), "--strictPort"],
            cwd=FRONTEND_DIR,
            env={**os.environ, "VITE_API_TARGET": runtime["backend_url"]},
            log_path=RESULTS_DIR / "frontend.log",
        )
        frontend_pid = frontend.pid
        if not _wait_for_http(runtime["frontend_url"]):
            raise RuntimeError(
                f"Refreshed frontend failed to start; see {RESULTS_DIR / 'frontend.log'}"
            )
        editor = runtime.get("editor")
        if not editor:
            editor_password = secrets.token_urlsafe(14)
            ensure_acceptance_editor(
                runtime["backend_url"],
                admin_username=runtime["admin"]["username"],
                admin_password=runtime["admin"]["password"],
                editor_username="accept-editor",
                editor_password=editor_password,
            )
            editor = {"username": "accept-editor", "password": editor_password}
        refreshed = {
            **runtime,
            "backend_pid": backend_pid,
            "frontend_pid": frontend_pid,
            "storage_env": storage_env,
            "vault_key": vault_key,
            "editor": editor,
        }
        _write_runtime(refreshed)
        _print_runtime(refreshed)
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
    parser.add_argument("command", choices=("init", "refresh", "status", "cleanup"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.command == "init":
        return _initialize()
    if args.command == "refresh":
        return _refresh()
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
