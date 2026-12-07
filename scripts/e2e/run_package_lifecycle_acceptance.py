"""Start and inspect the isolated #120 package-lifecycle acceptance runtime."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.e2e._database import db_dsn, reset_database  # noqa: E402
from scripts.e2e._expansion_process import start_process, stop_processes  # noqa: E402
from scripts.e2e._expansion_seed import AcceptanceApi, seed_expansion_environment  # noqa: E402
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

RUNTIME_PATH = PROJECT_ROOT / "data" / "e2e-package-lifecycle-acceptance.json"
FRONTEND_DIR = PROJECT_ROOT / "frontend"
STORAGE_ENV_KEYS = (
    "AGENT_LEGION_S3_ENDPOINT",
    "AGENT_LEGION_S3_PUBLIC_ENDPOINT",
    "AGENT_LEGION_S3_BUCKET",
    "AGENT_LEGION_S3_REGION",
    "AGENT_LEGION_S3_ACCESS_KEY",
    "AGENT_LEGION_S3_SECRET_KEY",
)


def read_runtime() -> dict | None:
    if not RUNTIME_PATH.exists():
        return None
    return json.loads(RUNTIME_PATH.read_text(encoding="utf-8"))


def write_runtime(runtime: dict) -> None:
    RUNTIME_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = RUNTIME_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(runtime, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.chmod(0o600)
    temporary.replace(RUNTIME_PATH)


def print_runtime(runtime: dict) -> None:
    public = {
        key: runtime[key]
        for key in (
            "frontend_url",
            "backend_url",
            "database",
            "data_dir",
            "admin",
            "viewer",
            "editor",
            "seed",
        )
    }
    print(json.dumps(public, ensure_ascii=False, indent=2))


def backend_env(
    database: str, data_dir: Path, vault_key: str, storage_env: dict[str, str]
) -> dict[str, str]:
    env = dict(os.environ)
    for key in _CMS_ENV_KEYS:
        env[key] = ""
    env["PATH"] = f"{PROJECT_ROOT / 'data' / 'bin'}:{env.get('PATH', '')}"
    env.update(
        {
            "AGENT_LEGION_SKIP_DOTENV": "1",
            "AGENT_LEGION_DATABASE_URL": db_dsn(database),
            "AGENT_LEGION_DATA_DIR": str(data_dir),
            "AGENT_LEGION_VAULT_MASTER_KEY": vault_key,
            **storage_env,
        }
    )
    return env


def isolated_storage(data_dir: Path) -> TemporaryObjectStorage:
    previous = {key: os.environ.get(key) for key in STORAGE_ENV_KEYS}
    for key in STORAGE_ENV_KEYS:
        os.environ.pop(key, None)
    try:
        return ensure_object_storage(data_dir, PROJECT_ROOT.name)
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def seed_lifecycle(runtime: dict) -> dict:
    from scripts.e2e._expansion_seed import SOURCE_ID, TARGET_ID

    seed = seed_expansion_environment(
        PROJECT_ROOT,
        runtime["backend_url"],
        admin_username=runtime["admin"]["username"],
        admin_password=runtime["admin"]["password"],
        viewer_username=runtime["viewer"]["username"],
        viewer_password=runtime["viewer"]["password"],
    )
    api = AcceptanceApi(runtime["backend_url"])
    api.post("/api/auth/login", runtime["admin"])
    api.post(f"/api/worker/pause?workspace_id={SOURCE_ID}")
    queued = api.post(
        f"/api/workspaces/{SOURCE_ID}/runs",
        {"items": [{"type": "text", "filename": "queued.txt", "content": "queued for retry\n"}]},
    )
    failed_job_id = queued["job_ids"][0]
    package = api.post(
        f"/api/workspaces/{SOURCE_ID}/jobs/package",
        {"job_ids": [seed["source_job_ids"][0], failed_job_id]},
    )
    failed_package_id = int(package["package_id"])
    if package.get("package_status") != "ready_with_failures":
        raise RuntimeError(f"Expected a partial package, got {package}")
    api.request(
        "PATCH",
        f"/api/workspaces/{SOURCE_ID}/packages/{failed_package_id}",
        json={"locked": True},
    )
    api.put(
        f"/api/workspaces/{TARGET_ID}/members",
        {"user_id": seed["viewer_user_id"], "role": "editor"},
    )
    editor = api.post(
        "/api/users", {**runtime["editor"], "display_name": "Package Editor", "role": "member"}
    )
    for workspace_id in (SOURCE_ID, TARGET_ID):
        api.put(
            f"/api/workspaces/{workspace_id}/members", {"user_id": editor["id"], "role": "editor"}
        )
    return {
        **seed,
        "ready_package_id": seed["package_id"],
        "failed_package_id": failed_package_id,
        "failed_job_id": failed_job_id,
        "editor_user_id": editor["id"],
    }


def initialize() -> int:
    existing = read_runtime()
    if existing and _wait_for_http(f"{existing['backend_url']}/api/health", timeout=1):
        print_runtime(existing)
        return 0
    from cryptography.fernet import Fernet

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    slug = re.sub(r"[^a-zA-Z0-9_]", "_", PROJECT_ROOT.name).lower()
    database = f"agent_legion_pkg_{slug}_{stamp.replace('-', '_')}"
    data_dir = PROJECT_ROOT / "data" / f"e2e-package-lifecycle-{stamp}"
    results_dir = data_dir / "results"
    backend_port = _find_free_port()
    frontend_port = _find_free_port()
    backend_url = f"http://127.0.0.1:{backend_port}"
    frontend_url = f"http://127.0.0.1:{frontend_port}"
    vault_key = Fernet.generate_key().decode("utf-8")
    runtime = {
        "database": database,
        "data_dir": str(data_dir),
        "backend_url": backend_url,
        "frontend_url": frontend_url,
        "backend_pid": 0,
        "frontend_pid": 0,
        "vault_key": vault_key,
        "admin": {"username": "accept-admin", "password": secrets.token_urlsafe(14)},
        "viewer": {"username": "accept-viewer", "password": secrets.token_urlsafe(14)},
        "editor": {"username": "accept-editor", "password": secrets.token_urlsafe(14)},
    }
    reset_database(database)
    data_dir.mkdir(parents=True)
    results_dir.mkdir(parents=True)
    storage: TemporaryObjectStorage | None = None
    try:
        storage = isolated_storage(data_dir)
        runtime["s3_container"] = storage.container_name
        runtime["storage_env"] = storage.env
        ensure_velites_binary()
        if not _frontend_bundle_fresh():
            _build_frontend()
        backend = start_process(
            _backend_command(backend_port),
            cwd=PROJECT_ROOT,
            env=backend_env(database, data_dir, vault_key, storage.env),
            log_path=results_dir / "backend.log",
        )
        runtime["backend_pid"] = backend.pid
        if not _wait_for_http(f"{backend_url}/api/health"):
            raise RuntimeError(f"Backend failed to start; see {results_dir / 'backend.log'}")
        frontend = start_process(
            ["npm", "run", "preview", "--", "--port", str(frontend_port), "--strictPort"],
            cwd=FRONTEND_DIR,
            env={**os.environ, "VITE_API_TARGET": backend_url},
            log_path=results_dir / "frontend.log",
        )
        runtime["frontend_pid"] = frontend.pid
        if not _wait_for_http(frontend_url):
            raise RuntimeError(f"Frontend failed to start; see {results_dir / 'frontend.log'}")
        runtime["seed"] = seed_lifecycle(runtime)
        write_runtime(runtime)
        print_runtime(runtime)
        return 0
    except BaseException:
        stop_processes(runtime)
        if storage is not None:
            storage.close()
        raise


def status() -> int:
    runtime = read_runtime()
    if runtime is None:
        print("No package lifecycle acceptance runtime.")
        return 1
    healthy = _wait_for_http(f"{runtime['backend_url']}/api/health", timeout=1)
    print(json.dumps({"healthy": healthy}, ensure_ascii=False))
    print_runtime(runtime)
    return 0 if healthy else 1


def stop() -> int:
    runtime = read_runtime()
    if runtime is None:
        print("No package lifecycle acceptance runtime.")
        return 0
    stop_processes(runtime)
    container = str(runtime.get("s3_container", ""))
    if container.startswith("agent-legion-e2e-s3-"):
        TemporaryObjectStorage({}, container).close()
    print("Acceptance processes stopped; database and data directory were preserved.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "status", "stop"), nargs="?", default="status")
    args = parser.parse_args()
    if args.command == "init":
        return initialize()
    if args.command == "stop":
        return stop()
    return status()


if __name__ == "__main__":
    raise SystemExit(main())
