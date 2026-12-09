"""Worker-eligibility cache keyed by code and exact dependency identity."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from server.app.agent_broker.code_import_scan import scan_imports as _scan
from server.app.workflows.python_resource_declarations import dependency_eligibility_identity
from server.app.workflows.shared_resources import resource_freeze_from_run
from shared.python_dependencies import normalize_python_dependency

_CACHE_LIMIT = 1024
_cache: dict[str, bool] = {}
_cache_lock = threading.Lock()


def is_worker_eligible(
    code_text: str,
    repo_root: Path,
    *,
    python_dependencies: Mapping[str, Mapping[str, Any]] | None = None,
) -> bool:
    """True when the code's import closure fits the Worker bundle contract."""
    digest = hashlib.sha256(code_text.encode("utf-8")).hexdigest()
    identity: dict[str, dict[str, Any]] = {}
    for resource_id, dependency in (python_dependencies or {}).items():
        manifest_hash = dependency.get("manifest_hash")
        if not isinstance(manifest_hash, str) or not manifest_hash:
            raise ValueError("python dependency eligibility requires an exact manifest hash")
        identity[str(resource_id)] = {
            **normalize_python_dependency(
                {"root": dependency.get("root"), "imports": dependency.get("imports")},
                f"resource {resource_id}",
            ),
            "manifest_hash": manifest_hash,
        }
    cache_key = digest
    python_imports = frozenset(
        name for dependency in identity.values() for name in dependency["imports"]
    )
    if identity:
        cache_key = hashlib.sha256(
            json.dumps(
                {"code_hash": digest, "python_dependencies": identity},
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
    with _cache_lock:
        cached = _cache.get(cache_key)
    if cached is not None:
        return cached
    eligible = _scan(code_text, repo_root, python_imports)
    with _cache_lock:
        if len(_cache) >= _CACHE_LIMIT:
            _cache.clear()
        _cache[cache_key] = eligible
    return eligible


def is_node_worker_eligible(
    code_text: str, repo_root: Path, job_db: Any, job: Mapping[str, Any], node: Any
) -> bool:
    identity: dict[str, dict[str, Any]] = {}
    if node.python_dependencies:
        run = job_db.get_run(str(job.get("run_id") or ""))
        identity = dependency_eligibility_identity(resource_freeze_from_run(run), node.key)
        if set(identity) != {item.resource_id for item in node.python_dependencies}:
            raise ValueError("python dependency declaration differs from the run freeze")
    if identity:
        return is_worker_eligible(code_text, repo_root, python_dependencies=identity)
    return is_worker_eligible(code_text, repo_root)
