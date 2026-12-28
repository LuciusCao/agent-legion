"""Actual Host/Worker sandbox runtime evidence for disposable measurement."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from scripts.stress.worker_resource_host_code import host_code_sandbox_metadata
from scripts.stress.worker_resource_measurement import sanitize_log_text


def _bounded(text: object, limit: int) -> str:
    return str(text).encode("utf-8")[:limit].decode("utf-8", "ignore")


_RUNTIME_PROBE = r"""
import json, os, stat, subprocess, sys

proc = sys.argv[1] if len(sys.argv) > 1 else "/proc"
bwrap = sys.argv[2] if len(sys.argv) > 2 else "/usr/bin/bwrap"


def read(path):
    try:
        with open(path, encoding="utf-8") as stream:
            return stream.read()
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"


def command(argv):
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}
    return {
        "returncode": result.returncode,
        "stdout": result.stdout[-512:],
        "stderr": result.stderr[-2048:],
    }


def mount(path):
    text = read(proc + "/self/mountinfo")
    if text.startswith(("FileNotFoundError:", "PermissionError:")):
        return {"error": text}
    best = None
    for line in text.splitlines():
        left, separator, right = line.partition(" - ")
        fields = left.split()
        if not separator or len(fields) < 6:
            continue
        point = fields[4].replace("\\040", " ")
        if path == point or path.startswith(point.rstrip("/") + "/"):
            if best is None or len(point) > len(best[0]):
                options = fields[5].split(",") + right.split()[2].split(",")
                best = point, "nosuid" in options
    return {"mount_point": best[0], "nosuid": best[1]} if best else {"error": "no mount"}


status_text = read(proc + "/self/status")
status = {}
keys = "Uid Gid Securebits CapPrm CapInh CapAmb"
keys += " CapEff CapBnd NoNewPrivs Seccomp Seccomp_filters"
for line in status_text.splitlines():
    key, separator, value = line.partition(":")
    if separator and key in keys.split():
        status[key] = value.strip()
if not status:
    status["error"] = status_text
realpath = os.path.realpath(bwrap)
bwrap_evidence = {"realpath": realpath, "mount": mount(realpath), "tmp_mount": mount("/tmp")}
try:
    mode = os.stat(realpath).st_mode
    bwrap_evidence.update(
        {"mode": f"{stat.S_IMODE(mode):04o}", "setuid": bool(mode & stat.S_ISUID)}
    )
except OSError as exc:
    bwrap_evidence["error"] = f"{type(exc).__name__}: {exc}"
bwrap_evidence["version"] = command([realpath, "--version"])
smoke = [realpath, "--die-with-parent", "--unshare-pid", "--unshare-net"]
for root in ("/usr", "/lib", "/lib64", "/bin", "/sbin", "/etc", "/opt"):
    if os.path.isdir(root):
        smoke += ["--ro-bind", root, root]
smoke += ["--tmpfs", "/tmp", "--dev", "/dev", "--proc", "/proc", "--", "/bin/true"]
bwrap_evidence["smoke"] = command(smoke)
print(
    json.dumps(
        {
            "identity": {"uid": os.getuid(), "gid": os.getgid(), "groups": os.getgroups()},
            "status": status,
            "app_armor_current": read(proc + "/self/attr/current").strip(),
            "bwrap": bwrap_evidence,
        },
        sort_keys=True,
    )
)
"""


def _compose_security(run: Any) -> dict[str, Any]:
    document = json.loads(run.compose("config", "--format", "json", capture=True))
    result = {}
    for service in ("host", "worker"):
        config = document["services"][service]
        result[service] = {
            "cap_add": config.get("cap_add", []),
            "security_opt": config.get("security_opt", []),
            "privileged": config.get("privileged", False),
            "user": config.get("user", ""),
        }
    return result


def _inspect_security(container: str) -> dict[str, Any]:
    output = subprocess.run(
        [
            "docker",
            "inspect",
            "--format",
            "{{json .HostConfig.CapAdd}}|{{json .HostConfig.SecurityOpt}}",
            container,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    cap_add, security_opt = (json.loads(value) or [] for value in output.split("|"))
    return {"cap_add": cap_add, "security_opt": security_opt}


def inspect_security(run: Any, service: str) -> dict[str, Any]:
    container = run.compose("ps", "-q", service, capture=True).strip()
    if not container or "\n" in container:
        raise RuntimeError(f"expected one {service} container")
    return _inspect_security(container)


def process_evidence(run: Any, service: str) -> dict[str, Any]:
    command = ["exec", "-T", service, "python3", "-c", _RUNTIME_PROBE]
    command += ["/proc", "/usr/local/sbin/bwrap" if service == "host" else "/usr/bin/bwrap"]
    evidence = json.loads(run.compose(*command, capture=True))
    if not isinstance(evidence, dict):
        raise RuntimeError(f"invalid {service} runtime probe shape")
    unavailable = str(evidence.get("app_armor_current", "")).startswith("OSError: [Errno 22]")
    if unavailable and "apparmor:unconfined" in inspect_security(run, service)["security_opt"]:
        evidence["app_armor_current"] = "unconfined (inspect verified; attr unavailable)"
    return evidence


def add_host_code_sandbox_metadata(run: Any, iteration_dir: Path) -> None:
    if run.args.code_concurrency != 0:
        return
    path = iteration_dir / "metadata.json"
    metadata = json.loads(path.read_text(encoding="utf-8"))
    metadata["measurement"]["host_code_sandbox"] = host_code_sandbox_metadata(run)
    path.write_text(json.dumps(metadata, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def write_host_code_runtime_evidence(run: Any, iteration_dir: Path) -> None:
    evidence = {"compose": _compose_security(run), "containers": {}}
    for service in ("host", "worker"):
        evidence["containers"][service] = {
            "inspect": inspect_security(run, service),
            "process": process_evidence(run, service),
        }
    text = json.dumps(evidence, indent=2, sort_keys=True)
    (iteration_dir / "host-code-runtime.json").write_text(
        _bounded(sanitize_log_text(text, run.secrets), 65536) + "\n", encoding="utf-8"
    )


def write_host_code_runtime_evidence_safely(run: Any, iteration_dir: Path) -> None:
    try:
        write_host_code_runtime_evidence(run, iteration_dir)
    except Exception as exc:
        (iteration_dir / "host-code-runtime-error.txt").write_text(
            _bounded(sanitize_log_text(f"{type(exc).__name__}: {exc}", run.secrets), 65536) + "\n",
            encoding="utf-8",
        )
