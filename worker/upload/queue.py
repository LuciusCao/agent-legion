"""Bounded, disk-backed result upload queue for Agent Worker executions.

Decouples "the Agent process finished" from "the result reached the Host":
the execution thread releases its slot at process exit and hands everything
after that point — model-error scan, events compression, archive build,
artifact upload, result report — to this queue. Upload concurrency stays
small (default 4) so a completion wave of dozens of executions never turns
into a transfer storm against the Host.

Two lanes share one scheduler (worker/upload/scheduler.py): the bulk lane
runs prepare + artifact uploads, the report lane runs the final report and
is drained strictly first, so a completion wave cannot delay small reports
behind other tasks' bulk transfers. The lane limit is hot-adjustable via
``set_max_concurrency``.

Durability: every task writes an ``upload_pending.json`` marker into its
execution dir before entering the queue; the marker is removed only after
the Host accepts the result. A crashed Worker rescans it on startup and
re-enters through the bulk lane (CAS is content-addressed and direct staging
keys are execution-stable, so re-upload is harmless). Markers that cannot be unlinked after the upload's
final outcome settled (unwritable execution dir, #1174 F3) are skipped on
rescan via the state-side tombstone instead of re-reporting forever.

Lease ownership: the lease heartbeat keeps beating through the upload
(per-execution threads before #352; the per-Worker batch registry after). It
is quiesced for the final report and resumed only while a transient report
failure backs off (worker/upload/heartbeat.py). #644: a beat-plane lost
verdict (409 family) or a 409 report answer is TERMINAL for the delivery —
the task's shared ``ownership_lost`` event stops the retry loop, the marker
is dropped and the execution dir is discarded via the #564 ownership check,
so a dead lease can neither spin unbounded report retries nor hammer the
Host with re-registered beats. A task condemned before bulk skips prepare
and transfer outright. The queue also owns a per-execution handoff barrier:
a re-claimed attempt condemns and fully drains the prior uploader before it
may reuse ``work_root/<execution_id>``. That barrier, rather than point-in-time
checks before individual file operations, is the filesystem safety boundary;
the checks remain for prompt cancellation and bounded lane occupancy.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from worker._atomic import atomic_write
from worker.artifact.upload import upload_artifact_direct as upload_artifact_direct
from worker.runtime.controls import MAX_DYNAMIC_CONCURRENCY
from worker.upload import heartbeat as upload_heartbeat
from worker.upload import report_events
from worker.upload.cleanup import drop_marker, restore_task_from_marker
from worker.upload.constants import PENDING_FILENAME as PENDING_FILENAME
from worker.upload.control import BulkOutcome
from worker.upload.direct_spool import transfer_prepared
from worker.upload.handoff import UploadHandoff
from worker.upload.report import report_task
from worker.upload.task import PendingUploadExists as PendingUploadExists
from worker.upload.task import UploadTask

if TYPE_CHECKING:
    from worker.execution.heartbeat_batch import BatchHeartbeatRegistry

# MAX_ERROR_MESSAGE_CHARS 的定义在 result_metadata（failed_metadata 的截断
# 上限）；execution_run 沿本模块导入，`as` 惯用法重导出而非再定义一份副本。
from worker.upload.prepare import prepare_or_failed
from worker.upload.result_metadata import (
    MAX_ERROR_MESSAGE_CHARS as MAX_ERROR_MESSAGE_CHARS,
)
from worker.upload.scheduler import LaneScheduler
from worker.upload.spool_accounting import SpoolAccounting

_RETRY_BASE_SECONDS = 2.0
_RETRY_CAP_SECONDS = 60.0
_HEARTBEAT_JOIN_SECONDS = 5.0


class UploadQueue:
    def __init__(
        self,
        client: Any,
        status: Any,
        *,
        max_concurrency: int = 4,
        heartbeat_interval: float = 15.0,
        stop: threading.Event | None = None,
        heartbeat_registry: BatchHeartbeatRegistry | None = None,
    ) -> None:
        self._client = client
        self._status = status
        self._heartbeat_interval = heartbeat_interval
        self._heartbeat_registry = heartbeat_registry
        # 调用方未给 stop 时自建（单测路径）；生产由 worker 服务注入共享事件。
        self._stop = stop if stop is not None else threading.Event()
        self._scheduler = LaneScheduler(
            MAX_DYNAMIC_CONCURRENCY, max_concurrency, thread_name_prefix="agent-upload"
        )
        self._handoff = UploadHandoff()
        self._spool = SpoolAccounting()

    def set_heartbeat_registry(self, registry: BatchHeartbeatRegistry) -> None:
        """Attach the per-Worker batch heartbeat coordinator (#352), once,
        after construction; queued upload tasks register their leases with
        it instead of owning single-beat threads."""
        self._heartbeat_registry = registry

    @property
    def depth(self) -> int:
        """Tasks queued or in flight; the claim loop reads this for backpressure."""
        return self._handoff.depth

    @property
    def spool_bytes(self) -> int:
        return self._spool.total

    def spool_backpressure(self, work_root: Path, *, max_bytes: int, min_free_bytes: int) -> bool:
        return self._spool.blocked(work_root, max_bytes=max_bytes, min_free_bytes=min_free_bytes)

    def set_max_concurrency(self, value: int) -> None:
        """热更新上传并发：调大立即补位，调小不抢占、在途任务自然跑完。"""
        self._scheduler.set_limit(value)

    def _arm_heartbeat(self, task: UploadTask) -> None:
        if task.heartbeat_armed:
            return
        task.heartbeat_registry = self._heartbeat_registry
        task.heartbeat_thread = upload_heartbeat.start_upload_heartbeat(
            self._client, task, self._heartbeat_interval
        )
        task.heartbeat_armed = True

    def submit(self, task: UploadTask) -> None:
        """Persist the pending marker and arm its lease before queueing delivery.

        Marker first: a crash between the two loses at most the result (the
        Host requeues after the lease expires), never reports twice."""
        self._handoff.begin(task)
        try:
            self._persist_task(task)
            self._spool.update(task)
            # upsert: 重启恢复的任务在 reporter 里尚无条目，积压期间也要以
            # queued_upload 可见。
            self._status.upsert_phase(task.execution_id, "queued_upload", **task.status_fields)
            task.report_timer = report_events.UploadReportTimer()
            self._arm_heartbeat(task)
            self._scheduler.submit(lambda: self._deliver_bulk(task))
        except Exception:
            # #204 broad-except audit: handoff 注册后的同步提交事务横跨 JSON
            # 序列化、marker I/O、status reporter 与 scheduler，逃逸族混族；
            # 任一路径失败都尚未向调用方承诺入队，必须统一撤销本机 barrier 与
            # 已武装心跳；marker 若已落盘则保留给重启 restore。裸 re-raise 保留原异常。
            if task.heartbeat_armed:
                upload_heartbeat.prune_heartbeat(
                    task.heartbeat_registry,
                    task.heartbeat_stop,
                    task.execution_id,
                    task.lease_id,
                )
                if task.heartbeat_thread is not None:
                    task.heartbeat_thread.join(timeout=2)
                    task.heartbeat_thread = None
                task.heartbeat_armed = False
            self._handoff.cancel_begin(task)
            raise

    def wait_for_prior_upload(
        self,
        execution_id: str,
        lease_id: str,
        stop: threading.Event,
        ownership_lost: threading.Event | None = None,
        execution_generation: int | None = None,
    ) -> bool:
        """Fence execution-dir reuse behind the prior upload's full teardown.

        A Host requeue can send the same execution back to this Worker while
        the old attempt is still preparing/uploading its result. Both attempts
        otherwise address ``work_root/<execution_id>``. The new execution lane
        calls this method after registering its heartbeat but before touching
        that directory: a different-lease uploader is condemned, then the new
        lane waits until marker/directory cleanup and queue accounting finish.

        Returns False when Worker shutdown or the incoming lease's own lost
        verdict interrupts the wait.
        """
        return self._handoff.wait_for_prior(
            execution_id, lease_id, stop, ownership_lost, execution_generation
        )

    def restore(self, work_root: Path) -> int:
        """Re-queue executions whose results never reached the Host.

        Marker intake goes through ``cleanup.restore_task_from_marker``
        (#1174 F3): unreadable markers stay on disk for identified recovery,
        and markers whose terminal outcome was already finalized but whose unlink failed
        (unwritable execution dir) are skipped via the state-side tombstone —
        re-reporting them would only replay the Host's idempotent 204/409.

        #1174 二轮 P3-1：单目录隔离——marker 重写（submit 的原子写）在
        不可写目录上抛 OSError 时跳过该 marker 记日志，本方法不再上抛：
        restore 跑在 executor 启动路径上（main() 之前无兜底层），裸调用
        的逃逸 = 退出码 1 = supervisor 退避无限重启（整卷 EROFS 下是启动
        崩溃循环）。滞留 marker 留给下次启动重试 / 24h stale sweeper。
        """
        self._spool.rebuild(work_root)
        restored = 0
        try:
            children = sorted(work_root.iterdir())
        except OSError:
            return 0
        for child in children:
            try:
                marker = child / PENDING_FILENAME
                if not child.is_dir() or not marker.is_file():
                    continue
                task = restore_task_from_marker(child, work_root)
                if task is None:
                    continue
                self.submit(task)
            except OSError as exc:
                # 窄捕获（OSError）：目录探测（is_dir/is_file 的 stat 在缺
                # x 权限目录上抛 EACCES）与 submit 的 marker 重写（mkstemp/
                # replace 的 EACCES/EROFS）失败族。吞是对的：submit 已自撤销
                # handoff 后重抛，这里按目录隔离——一个坏目录不得阻断其余
                # 恢复，更不得逃出启动路径（supervisor 重启循环）。marker
                # 原样保留，语义退化为「下次启动再试」，与 tombstone 写失败
                # 的 fail-open 同族。日志保全：print 记录目录与异常。
                print(f"upload restore skipped {child}: {exc}", flush=True)
                continue
            restored += 1
        return restored

    def shutdown(self) -> None:
        # Tasks watch the shared stop event and bail out of retry loops quickly.
        self._scheduler.shutdown()

    def _deliver_bulk(self, task: UploadTask) -> None:
        """bulk 车道入口：prepare + artifact 上传，完成后挂入 report 车道。"""
        report_events.mark(task, "bulk_start")
        self._arm_heartbeat(task)
        try:
            # #644 codex3 P1：判死任务在 bulk 入口终止（危害链与论证见
            # _condemned_before_bulk 的 docstring）——零压缩、零上传、零 report。
            if self._condemned_before_bulk(task):
                print(
                    f"upload task condemned {task.execution_id}: lease lost before bulk",
                    flush=True,
                )
                outcome: BulkOutcome = "lost"
            else:
                outcome = self._bulk_transfer(task)
        except Exception as exc:
            # #204 broad-except audit: bulk 车道任务的存活安全网。
            # _bulk_transfer 的已知失败族（unavailable spool、rejected 判败、
            # HostRequestError 终态、传输重试、判死中止）都在内部处理，逃到
            # 这里的是意外路径——但车道函数跑在 LaneScheduler 的池线程里，
            # 未捕获异常会落进无人读取的 Future 而完全静默，这里既是安全
            # 网也是唯一日志点。吞是对的：ready=False 走 _finalize（心跳
            # quiesce、深度记账），pending marker 原样保留，下次启动
            # restore 重新投递。日志保全：print 记录 execution_id 与异常
            # （仅消息、无堆栈，见 #298 审计报告的观察项）。
            print(f"upload task crashed for {task.execution_id}: {exc}", flush=True)
            outcome = "lost" if task.ownership_lost.is_set() else "aborted"
        if outcome == "ready":
            try:
                # 心跳保持跳动直到 report 前才 quiesce：report 车道排队期间
                # 租约仍需 proof of life。
                self._scheduler.submit(lambda: self._deliver_report(task), priority=True)
                return
            except RuntimeError:
                pass  # 调度器已关停；marker 留给下次启动恢复
            outcome = "aborted"
        try:
            if outcome == "lost":
                # #1174 二轮 P3-3：lost 收尾形态随 drop_marker 传入（tombstone
                # 记录 delivered/rejected/lost）。
                drop_marker(task, outcome)
        except Exception as exc:
            # #204 broad-except audit: lost 已是终态，marker/目录清理失败不能
            # 卡死 handoff；记录失败并让 stale sweeper / 下一 attempt 收口。
            print(f"upload cleanup failed for {task.execution_id}: {exc}", flush=True)
        finally:
            self._finalize(task, outcome)

    def _deliver_report(self, task: UploadTask) -> None:
        """report 车道入口：quiesce 心跳 → report → 删 marker 清目录。"""
        report_events.mark(task, "report_start")
        outcome = "aborted"
        try:
            outcome = report_task(
                self._client,
                task,
                self._stop,
                self._heartbeat_interval,
                retry_base_seconds=_RETRY_BASE_SECONDS,
                retry_cap_seconds=_RETRY_CAP_SECONDS,
                heartbeat_join_seconds=_HEARTBEAT_JOIN_SECONDS,
            )
        except Exception as exc:
            # #204 broad-except audit: report 车道任务的存活安全网（同
            # _deliver_bulk：逃逸异常会落进无人读取的 Future，这里是唯一
            # 日志点）。_report 内部已处理重试族（RuntimeError 退避重试）
            # 与非 204 终态，逃到这里的是意外路径（如 marker.unlink 的
            # OSError）。吞是对的：finally 的 _finalize 必须执行——心跳
            # quiesce 与队列深度记账——marker 未删则下次启动 restore 重新
            # 投递（重复 report 由 Host 侧租约 409 幂等拒绝）。日志保全：
            # print 记录 execution_id 与异常（仅消息、无堆栈）。
            print(f"upload report crashed for {task.execution_id}: {exc}", flush=True)
        finally:
            self._finalize(task, outcome)

    def _finalize(self, task: UploadTask, outcome: str) -> None:
        if not self._handoff.start_finalize(task):
            return
        try:
            upload_heartbeat.prune_heartbeat(
                task.heartbeat_registry, task.heartbeat_stop, task.execution_id, task.lease_id
            )
            if task.heartbeat_thread is not None:
                task.heartbeat_thread.join(timeout=2)
                task.heartbeat_thread = None
            self._status.finish(task.execution_id)
            # #551：每个上传任务一条 execution.reported（分段耗时 + 结局）。
            report_events.note_execution_reported(task, outcome)
        finally:
            # 先完成本 attempt 的 spool 记账，再释放目录 handoff；新 attempt
            # 重建目录后不得被旧任务的迟到账目覆盖。
            self._spool.update(task)
            self._handoff.complete_finalize(task)

    def _persist_task(self, task: UploadTask) -> None:
        atomic_write(
            task.execution_dir / PENDING_FILENAME,
            json.dumps(task.to_json(), ensure_ascii=False),
        )

    def _bulk_transfer(self, task: UploadTask) -> BulkOutcome:
        """prepare + artifact 上传；只返回结局，finalize 由车道外层唯一持有。"""
        if self._stop.is_set():
            return "aborted"
        self._status.set_phase(task.execution_id, "uploading")
        metadata, archive, outputs = prepare_or_failed(task)
        report_events.mark(task, "prepare_done")
        if self._condemned_before_bulk(task):
            return "lost"
        outcome = transfer_prepared(self, task, metadata, archive, outputs)
        if outcome == "ready":
            report_events.mark(task, "bulk_done")
        return outcome

    def _condemned_before_bulk(self, task: UploadTask) -> bool:
        """Fast cancellation check; directory safety comes from the handoff barrier.

        A lost lease is terminal and should stop prepare/transfer promptly. A
        new local attempt cannot rebuild the shared execution_dir until this
        task's ``delivery_done`` event, so correctness does not depend on an
        impossible-to-make-atomic sequence of check-then-open calls.
        """
        return task.ownership_lost.is_set()
