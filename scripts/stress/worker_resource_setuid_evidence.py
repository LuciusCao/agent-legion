"""Actual root/direct-namespace evidence and fail-closed sandbox preflight."""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Mapping
from typing import Any

from scripts.stress.worker_resource_execution import ContractViolationError
from scripts.stress.worker_resource_host_code import HOST_CONFINEMENT_PROBE
from scripts.stress.worker_resource_runtime_evidence import process_evidence

_CAP_NET_ADMIN = 1 << 12
_CAP_SYS_ADMIN = 1 << 21
_REQUIRED_CAPS = _CAP_NET_ADMIN | _CAP_SYS_ADMIN
_APPARMOR_OK = {"unconfined", "unconfined (inspect verified; attr unavailable)"}
_WRAP_ARGS = ("sandbox", "wrap", "--cwd", "/tmp", "--", "/bin/true")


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
    if effective_caps & _REQUIRED_CAPS != _REQUIRED_CAPS:
        failures.append("Host CapEff lacks SYS_ADMIN,NET_ADMIN")
    if str(status.get("Seccomp")) != "0":
        failures.append("Host seccomp must be unconfined")
    if evidence.get("app_armor_current") not in _APPARMOR_OK:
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
    try:
        run.compose("exec", "-T", service, binary, *_WRAP_ARGS)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            f"{service} velites sandbox wrap preflight failed before measurement"
        ) from exc


def _require_host_confinement(run: Any) -> None:
    command = (
        "rm -f /etc/sandbox-escape && "
        "/usr/local/bin/velites-sandbox sandbox wrap --cwd /tmp -- /bin/sh -c "
        + shlex.quote(HOST_CONFINEMENT_PROBE)
        + '; rc=$?; rm -f /etc/sandbox-escape; test "$rc" -eq 0'
    )
    try:
        run.compose("exec", "-T", "host", "sh", "-c", command)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError("Host capability/remount preflight failed before measurement") from exc


def require_sandbox_ready(run: Any) -> None:
    _require_wrap(run, "worker", "/app/data/bin/velites")
    if run.args.code_concurrency == 0:
        require_host_namespace_profile(process_evidence(run, "host"))
        _require_wrap(run, "host", "/usr/local/bin/velites-sandbox")
        _require_host_confinement(run)
