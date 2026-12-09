"""Execution preparation for the Worker: stage one claimed execution locally.

Everything here runs before the Agent process starts: claim a stale-dir-free
workspace, download the bundle and input artifacts (through the shared
download semaphore), and render the command line. Failures raise and the
caller reports them as a failed execution via the upload queue.
"""

from __future__ import annotations

import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from worker.binary_resolution import resolve_binary
from worker.bundle_io import download_input_artifacts, safe_extract
from worker.claim_manifest import apply_live_manifest
from worker.execution.material import prepare_agent_material, validate_agent_material_command
from worker.execution.ownership import write_owner_marker
from worker.execution.pending import refuse_if_pending_upload
from worker.host.client import Client


@dataclass(frozen=True)
class PreparedExecution:
    manifest: dict[str, Any]
    command: list[str]


def substitute(value: str, paths: dict[str, str]) -> str:
    for key, replacement in paths.items():
        value = value.replace("{" + key + "}", replacement)
    return value


def prepare_execution(
    client: Client,
    claim: dict[str, Any],
    execution_dir: Path,
    download_slots: threading.Semaphore,
) -> PreparedExecution:
    execution_id = str(claim["execution_id"])
    node_key = str(claim["node_key"])
    bundle = execution_dir / "bundle.tar.gz"
    extracted = execution_dir / "bundle"
    job_dir = execution_dir / "job"
    run_dir = job_dir / "runs" / node_key / "worker"
    session_dir = run_dir / "session"
    prompt_file = run_dir / "prompt.md"
    if execution_dir.exists():
        # #203：marker 归属本 claim 的 lease 才拒绝（排队中的未投递结果）；
        # 旧 lease 的孤儿 marker（report 必 409）随 stale 目录一起清掉。
        refuse_if_pending_upload(execution_dir, claim)
        # Stale dir from a crashed run or a re-claimed execution: drop it.
        print(f"removing stale execution dir for {execution_id}", flush=True)
        shutil.rmtree(execution_dir, ignore_errors=True)
    execution_dir.mkdir(parents=True)
    # #564：重建后立刻落归属标记——从这一刻起目录归本 claim 的 lease，旧
    # attempt 的丢弃收尾（run.py deliver_result）按标记判定，不再误删。
    write_owner_marker(execution_dir, claim)
    job_dir.mkdir(parents=True)
    run_dir.mkdir(parents=True)
    session_dir.mkdir(parents=True)
    with download_slots:
        client.download(str(claim["bundle_url"]), bundle)
    manifest = apply_live_manifest(safe_extract(bundle, extracted), claim)
    live = claim.get("manifest")
    if isinstance(live, dict) and "material_download" in live:
        manifest["material_download"] = live["material_download"]
    download_input_artifacts(client, manifest, job_dir, download_slots)
    material_path = prepare_agent_material(manifest, execution_dir)
    command_spec = manifest["command_spec"]
    paths = {
        "job_dir": str(job_dir),
        "skill_dir": str(extracted / "skill"),
        "session_dir": str(session_dir),
        "session_name": f"agent-legion-{execution_id}",
        "prompt_file": str(prompt_file),
    }
    if material_path is not None:
        paths["material_path"] = material_path
    prompt_file.write_text(substitute(str(command_spec["prompt"]), paths), encoding="utf-8")
    command = [substitute(str(part), paths) for part in command_spec["command"]]
    validate_agent_material_command(manifest, command)
    if command and "/" not in command[0]:
        # 与启动预检同一解析（自带副本 data/bin 优先、PATH 兜底）：预检放行
        # 的 runtime 必须在 spawn 时解析到同一个二进制。
        command[0] = resolve_binary(command[0]) or command[0]
    return PreparedExecution(manifest=manifest, command=command)
