"""One claimed execution's run: prepare, spawn, wait, and hand off the result.

Split out of ``worker.executor`` for the file-size budget: the executor module
keeps the claim supervisor loop, this module owns the per-execution lifecycle
for both kinds — ``agent`` (Pi/velites runtime subprocess) and ``code``
(node code through the velites sandbox via ``worker.code_runner``).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

from worker import events
from worker._atomic import atomic_write
from worker.code_runner import cancel_executions, execute_code
from worker.execution.exit_watch import wait_for_exit
from worker.execution.heartbeat import ExecutionHeartbeat, start_lease_heartbeat
from worker.execution.ownership import MUTEX_WAIT_BOUND_SECONDS, discard_owned_dir, execution_mutex
from worker.execution.prepare import prepare_execution
from worker.execution.reactor import spawn_agent_pump
from worker.host.client import Client
from worker.process_lifecycle import AGENT_PGID_FILENAME, terminate
from worker.status import ExecutionStatusReporter
from worker.upload.identity import claim_task_identity
from worker.upload.queue import (
    MAX_ERROR_MESSAGE_CHARS,
    PendingUploadExists,
    UploadQueue,
    UploadTask,
)


class _OwnershipLostBeforeStart(RuntimeError):
    """The lease died during preparation, before the child was spawned."""


def agent_subprocess_env(environment: dict[str, str]) -> dict[str, str]:
    """Env for one agent subprocess: worker env + config overrides."""
    # Prepend the worker interpreter's bin dir (its own venv, carrying
    # `python`/`python3`) to PATH so agent bash sessions resolve the
    # interpreter regardless of the launch context; otherwise agents hunt it
    # with full-disk `find /` scans that flood fseventsd/Spotlight. The path
    # stays unresolved on purpose: resolving the `.venv/bin/python` symlink
    # would point at the base installation and bypass the venv.
    env = {**os.environ, **environment}
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    # LLM gateway token: pi reads it via the provider's apiKey
    # "$LLM_GATEWAY_TOKEN" interpolation; keep the worker env authoritative.
    env.pop("LLM_GATEWAY_TOKEN", None)
    if gateway_token := os.environ.get("LLM_GATEWAY_TOKEN", ""):
        env["LLM_GATEWAY_TOKEN"] = gateway_token
    return env


def deliver_result(
    client: Client,
    uploads: UploadQueue,
    status: ExecutionStatusReporter,
    task: UploadTask | None,
    heartbeat: ExecutionHeartbeat,
    execution_dir: Path,
    execution_id: str,
) -> None:
    """Shared post-exit tail: free the Host slot, then submit or discard."""
    if task is not None:
        # Free the Host-side execution slot BEFORE queueing the upload: from
        # here on the remaining work is pure I/O. 404 = Host predates the
        # endpoint (slot held until report, the old behavior); 409 = lease
        # gone, the result is moot — discard instead of uploading.
        try:
            released = client.release_slot(execution_id, task.lease_id)
        except Exception as exc:
            # #204 broad-except audit: best-effort 容量释放。release_slot
            # 故意无重试（见 host/transfer.py），逃逸族是 HTTP 传输层错误；
            # 但收窄无益且更糟：任何失败的后果空间一致且有界——Host 侧
            # slot 保持占用直到 report（404 旧语义），租约心跳仍在跳，结果
            # 照常投递。窄捕获放走编程错误会让 deliver_result 整体失败 =
            # 结果丢失、等租约过期重调度，严格更糟。日志保全：print 记录
            # 异常与降级后果（slot held until report）。
            print(
                f"release-slot failed for {execution_id}: {exc}; slot held until report",
                flush=True,
            )
        else:
            if released == 409:
                task = None
        if task is not None:
            heartbeat.adopt()
            # #352：上传接管后租约由 UploadQueue 在批量 registry 里续期
            # （submit 入队即接管；本线程不再碰该租约）。
            try:
                uploads.submit(task)
            except Exception:
                # #204 broad-except audit: compensate-then-bare-re-raise
                # （#233 模式，同 server/app/agent_broker/agent_bundle.py）。
                # 宽是因为 submit 的逃逸族混族（marker 原子写的 OSError、
                # 调度器已关停的 RuntimeError 等），而无论哪种失败都必须先
                # 停心跳再上抛——否则心跳泄漏、租约被一个已失败的任务续命。
                # 裸 re-raise 保留原始异常类型，由 executor 的 future reap
                # （executor.py）打印 traceback 兜底。
                heartbeat.shutdown()
                heartbeat.adopted.clear()
                raise
            return
    # Local discard: lease lost or release rejected — stop heartbeating and
    # drop the execution dir; the Host requeues after the lease expires.
    # #203：带未投递 marker 的目录归 UploadQueue 所有，保留待其投递后自清
    # （skip 分支的 marker 必属当前 lease；孤儿 marker 在 prepare 已随 stale
    # 目录清掉，走不到这里）。#564：归属标记不再指向本 lease（目录已被重新
    # claim 的 attempt 重建占用）或标记缺失时不得 rmtree——丢弃收尾只删能
    # 证明仍归自己的目录，证明不了的孤儿目录归 stale sweeper。
    heartbeat.shutdown()
    status.finish(execution_id)
    if discard_owned_dir(execution_dir, heartbeat.lease_id):
        shutil.rmtree(execution_dir, ignore_errors=True)


def run_execution(
    client: Client,
    claim: dict[str, Any],
    work_root: Path,
    environment: dict[str, str],
    heartbeat_interval: float,
    shutdown: threading.Event,
    shutdown_grace: float,
    status: ExecutionStatusReporter,
    uploads: UploadQueue,
    download_slots: threading.Semaphore,
    heartbeat_registry: Any | None = None,
) -> None:
    """Run one claimed execution and hand its result to the upload queue.
    Post-exit work (compression, archive, upload, report) belongs to the
    UploadQueue; the Host-side slot is released via release-slot right at exit.
    ``heartbeat_registry`` (#352) is the per-Worker batch heartbeat
    coordinator; None keeps the legacy inert facade (single-beat tests)."""
    execution_id = str(claim["execution_id"])
    lease_id = str(claim["lease_id"])
    # #564：Host 误判租约过期重排队后，本 Worker 可能立刻重新 claim 同一
    # execution_id 而旧 attempt 线程仍存活。per-execution 互斥锁把旧
    # attempt 的丢弃收尾与新 attempt 的 prepare 串行化——锁内任意时刻本
    # 进程只有一个 attempt 碰这个目录；锁外的新 attempt 只是排队等锁，
    # 旧 attempt 的下线只依赖自己的心跳 409（不依赖新 attempt），无死锁。
    # 等锁是有界等待（MUTEX_WAIT_BOUND_SECONDS 的依据见 ownership.py）：
    # 超时说明心跳面仍瘫痪、本 claim 的 lease 在 Host 侧已死或濒死——放弃
    # 本次 claim（不 prepare、不上报、不启动心跳），租约过期后由 Host 在
    # worker 恢复健康时重排。归属标记（ownership.py）是锁之外的正确性底线。
    with execution_mutex(execution_id, timeout=MUTEX_WAIT_BOUND_SECONDS) as acquired:
        if not acquired:
            print(f"abandoning claim of {execution_id}: attempt mutex busy", flush=True)
            return
        node_key = str(claim["node_key"])
        started_monotonic = time.monotonic()  # #490 wall clock anchor
        # Batch 2: kind='code' claims run the node code sandboxed instead of an
        # Agent runtime; absent kind = agent (old Hosts never send it).
        exec_kind = str(claim.get("kind") or "agent")
        execution_dir = work_root / execution_id
        job_dir = execution_dir / "job"
        run_dir = job_dir / "runs" / node_key / "worker"
        # agent 进程组记录：executor 被 SIGKILL 时 supervisor 按此 killpg 兜底。
        pgid_record = execution_dir / AGENT_PGID_FILENAME
        status_fields = events.status_fields(claim, run_dir, exec_kind)
        task_identity = claim_task_identity(claim)
        ownership_lost = threading.Event()
        heartbeat = start_lease_heartbeat(
            client,
            execution_id,
            lease_id,
            heartbeat_interval,
            ownership_lost,
            # 任一心跳拍都可能带回 Host 的 code 取消列表（协议 v2/v5 body）。
            on_cancelled=cancel_executions,
            registry=heartbeat_registry,
        )
        # #644 共享目录代际屏障：新 claim 的 register 会先判死旧 lease；在
        # prepare 删除/重建 work_root/<execution_id> 前，再等待旧 UploadTask
        # 完成 marker/目录收尾。散落在上传动作前的 ownership_lost 检查无法
        # 消除 check→文件打开之间的 TOCTOU，这个 handoff 才是唯一复用边界。
        # 新 lease 的 heartbeat 已经注册，等待期间仍会续租；status.start 放
        # 在屏障之后，避免旧任务的迟到 finish 删除新 attempt 的状态记录。
        generation = task_identity["execution_generation"]
        try:
            if (
                not uploads.wait_for_prior_upload(
                    execution_id, lease_id, shutdown, ownership_lost, generation
                )
                or ownership_lost.is_set()
            ):
                # The new lease can itself expire while the old uploader drains.
                # Revalidate after the handoff before any directory rebuild or
                # Agent/code side effect; the wait also observes this event so a
                # long in-flight transfer does not pin the dead claim here.
                heartbeat.shutdown()
                return
            status.start(execution_id, **status_fields)
        except Exception:
            # #204 broad-except audit: heartbeat registration now precedes
            # handoff/status publication. Any unexpected local failure in
            # those two collaborators must compensate that registration or
            # an unstarted claim stays renewed forever. Bare re-raise keeps
            # the original failure visible to the executor future reaper.
            heartbeat.shutdown()
            raise
        proc: subprocess.Popen[bytes] | None = None
        task: UploadTask | None = None
        try:
            if shutdown.is_set():
                task = UploadTask(
                    execution_id=execution_id,
                    lease_id=lease_id,
                    execution_dir=execution_dir,
                    node_key=node_key,
                    status_fields=status_fields,
                    **task_identity,
                    kind="prebuilt",
                    prebuilt_metadata={
                        "status": "cancelled",
                        "exit_code": 130,
                        "error_message": "Agent Worker is shutting down",
                        "command": [],
                    },
                )
            elif exec_kind == "code":
                status.set_phase(execution_id, "downloading")
                task = execute_code(
                    client,
                    claim,
                    execution_dir,
                    status_fields,
                    download_slots,
                    shutdown,
                    shutdown_grace,
                    ownership_lost,
                    heartbeat,
                    status,
                )
            else:
                status.set_phase(execution_id, "downloading")
                prepared = prepare_execution(client, claim, execution_dir, download_slots)
                manifest = prepared.manifest
                command = prepared.command
                events_file = run_dir / "events.jsonl"
                if ownership_lost.is_set():
                    raise _OwnershipLostBeforeStart
                status.set_phase(execution_id, "running")
                with events_file.open("wb") as output:
                    proc = subprocess.Popen(
                        command,
                        cwd=job_dir,
                        env=agent_subprocess_env(environment),
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
                    atomic_write(pgid_record, str(proc.pid))
                    heartbeat.proc_ref["proc"] = proc
                    # Drop token-delta spam as it streams by; deltas are discarded at upload time anyway.
                    pump = spawn_agent_pump(proc, output, execution_id, node_key, lease_id=lease_id)
                    # Fallback aligns with the Host product constant
                    # (agent_runtime.execution.EXECUTION_TIMEOUT_SECONDS = 1800);
                    # manifests always carry timeout_seconds, so this only covers
                    # hand-built/legacy manifests.
                    timeout = float(manifest.get("execution", {}).get("timeout_seconds", 1800))
                    exit_code, report_result = wait_for_exit(
                        proc, timeout, shutdown, shutdown_grace, ownership_lost
                    )
                    pump.join(timeout=10)
                if report_result:
                    task = UploadTask(
                        execution_id=execution_id,
                        lease_id=lease_id,
                        execution_dir=execution_dir,
                        node_key=node_key,
                        status_fields=status_fields,
                        **task_identity,
                        kind="process",
                        exit_code=exit_code,
                        expected_outputs=tuple(
                            str(name) for name in manifest.get("expected_outputs", [])
                        ),
                        command=tuple(command),
                        # #160 D12：直传 S3 的上传规格（空 = 旧 CAS 通道）。
                        artifact_uploads=dict(manifest.get("artifact_uploads") or {}),
                        # Host 下发的结果归档上限（0 = 未下发）。
                        max_archive_bytes=int(manifest.get("max_archive_bytes") or 0),
                    )
                # else: lease lost mid-run — the Host owns the outcome; nothing
                # to deliver, fall through to the local-discard path below.
            # #490 execution.completed：exit_code 读 task（agent 分支的局部变量
            # 在 code 分支未定义，读它会把每个 code claim 炸成 NameError）。
            events.note_run_outcome(claim, task, started_monotonic)
        except _OwnershipLostBeforeStart:
            # Preparation can spend long enough in bundle/input downloads for
            # the lease to expire. Do not start a command with side effects;
            # task stays None and the shared discard tail stops the heartbeat.
            print(f"abandoning prepared execution {execution_id}: lease lost", flush=True)
        except PendingUploadExists:
            # #203：execution_dir 属于本 claim 租约的排队中 pending 上传。上报假
            # failed 会经 submit() 覆盖 marker 丢掉旧结果，所以本次 claim 直接放
            # 弃：task 保持 None 走本地丢弃分支（marker 目录被豁免），停心跳让租
            # 约到期，由 Host 重新调度。孤儿 marker（旧 lease）在 prepare 已被清
            # 掉，不会进这里——最后一次 attempt 不为过期结果殉葬（P1）。
            print(f"skipping claim of {execution_id}: dir holds a pending upload", flush=True)
        except Exception as exc:
            # #204 broad-except audit: 单次执行的故意遏制边界（语义钉子：执行
            # 失败要转化为一次 failed 结果上报，而非异常逃逸）。try 体横跨下载、
            # spawn、等待与任务构造，逃逸族混族——传输错误、OSError、manifest
            # 畸形的 ValueError 等；deliver_result 在 try 之外，逃逸即丢结果、
            # 等租约过期后被 Host 重调度。吞是对的：降级产物是 prebuilt failed
            # report，str(exc) 截断后随 error_message 上报。日志保全：
            # traceback.print_exc() 先行输出完整堆栈。PendingUploadExists 已在
            # 上臂按 #203 语义单独处理，不会落进这里。
            traceback.print_exc()
            # #490 execution.failed：下载/spawn/等待抛异常（遏制边界），错误
            # 摘要随事件落盘。
            events.note_execution_failed(claim, exc, started_monotonic)
            task = UploadTask(
                execution_id=execution_id,
                lease_id=lease_id,
                execution_dir=execution_dir,
                node_key=node_key,
                status_fields=status_fields,
                **task_identity,
                kind="prebuilt",
                prebuilt_metadata={
                    "status": "failed",
                    "exit_code": 1,
                    "error_message": str(exc)[:MAX_ERROR_MESSAGE_CHARS],
                },
            )
        finally:
            if proc is not None and proc.poll() is None:
                terminate(proc, 5)
            pgid_record.unlink(missing_ok=True)
        deliver_result(client, uploads, status, task, heartbeat, execution_dir, execution_id)
