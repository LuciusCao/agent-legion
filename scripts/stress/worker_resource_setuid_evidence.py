"""Actual root/direct-namespace evidence and fail-closed sandbox preflight."""

from __future__ import annotations

import subprocess
from collections.abc import Mapping
from typing import Any

from scripts.stress.worker_resource_execution import ContractViolationError
from scripts.stress.worker_resource_runtime_evidence import process_evidence

_CAP_NET_ADMIN = 1 << 12
_CAP_SYS_ADMIN = 1 << 21


def require_host_namespace_profile(evidence: Mapping[str, Any]) -> None:
    failures: list[str] = []
    status = evidence.get("status") or {}
    uid_fields = str(status.get("Uid", "")).split()
    if len(uid_fields) < 2 or uid_fields[:2] != ["0", "0"]:
        failures.append(f"Host real/effective uid must be 0/0, got {uid_fields[:2]}")
    try:
        effective_caps = int(str(status.get("CapEff", "0")), 16)
    except ValueError:
        effective_caps = 0
    missing = [
        name
        for name, mask in (("SYS_ADMIN", _CAP_SYS_ADMIN), ("NET_ADMIN", _CAP_NET_ADMIN))
        if effective_caps & mask == 0
    ]
    if missing:
        failures.append(f"Host CapEff lacks {','.join(missing)}")
    if str(status.get("Seccomp")) != "0":
        failures.append("Host seccomp must be unconfined")
    if evidence.get("app_armor_current") not in {
        "unconfined",
        "unconfined (inspect verified; attr unavailable)",
    }:
        failures.append("Host AppArmor must be unconfined")
    bwrap = evidence.get("bwrap") or {}
    if bwrap.get("setuid") is not False or bwrap.get("mode") != "0755":
        failures.append("Host bwrap must be non-setuid (0755)")
    smoke = bwrap.get("smoke") or {}
    if smoke.get("returncode") != 0:
        failures.append(f"Host bwrap namespace smoke failed: {smoke.get('stderr', '')!r}")
    if failures:
        raise ContractViolationError(
            "Host code sandbox profile invalid before measurement: " + "; ".join(failures)
        )


def _require_wrap(run: Any, service: str, binary: str) -> None:
    arguments = (
        "exec",
        "-T",
        service,
        binary,
        "sandbox",
        "wrap",
        "--cwd",
        "/tmp",
        "--",
        "/bin/true",
    )
    try:
        run.compose(*arguments)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            f"{service} velites sandbox wrap preflight failed before measurement"
        ) from exc


def require_sandbox_ready(run: Any) -> None:
    _require_wrap(run, "worker", "/app/data/bin/velites")
    if run.args.code_concurrency == 0:
        require_host_namespace_profile(process_evidence(run, "host"))
        _require_wrap(run, "host", "/usr/local/bin/velites-sandbox")
