"""Periodic sweeps for the Agent execution queue.

Split out of ``broker.py`` so the broker module only carries the queue
protocol; mirrors the ``executors/_lease_*.py`` layout. Each function opens
its own transaction and takes the broker instance as its first argument.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from server.app.agent_broker.claim import cancel_request
from server.app.agent_broker.heartbeat_deferral import HeartbeatDeferral
from server.app.agent_broker.lease_reclaim_audit import ReclaimTally
from server.app.agent_broker.manifest_trim import MANIFEST_TRIM
from server.app.agent_broker.sweep_batch_reads import SWEEP_BATCH_LIMIT, batch_reads
from server.app.agent_broker.sweep_candidates import lock_current_candidates
from server.app.db.transaction import write_transaction
from server.app.executors._lease_control import sync_job_status
from server.app.workflows.sharding_requeue import (
    fail_shard_for_dead_execution,
    reset_shard_for_requeue,
)

if TYPE_CHECKING:
    from server.app.agent_broker.broker import AgentExecutionBroker

logger = logging.getLogger(__name__)

# Shared terminal 'done' write for the sweep paths: closes the request and
# slims the manifest back to the audit stub in the same statement
# (MANIFEST_TRIM per kind: code #142, agent #354).
_SWEEP_DONE_SQL = (
    "update agent_execution_requests set state='done', outcome_json=%s,"
    " finished_at=current_timestamp, manifest_json=" + MANIFEST_TRIM + " where execution_id=%s"
)


def sweep_expired_claims(broker: AgentExecutionBroker) -> list[str]:
    """Requeue Worker-lost claims without leaving the workflow node running."""
    cutoff = datetime.now(UTC) - timedelta(seconds=broker.lease_ttl_seconds)
    requeued: list[str] = []
    # (worker_id, workspace_id) pairs whose execution left the claimed
    # state in this sweep, for the status panel.
    released: list[tuple[str, str]] = []
    with write_transaction(broker.database_dsn) as conn:
        # #957: 每周期至多 SWEEP_BATCH_LIMIT 行，最老心跳优先，剩余留到下一
        # 周期——积压时单事务不再锁全部过期行。被 #566 延期的行最多停留
        # 2×TTL（硬截止后必走过期分支），挤占批额的时长有界。候选扫描刻意
        # 不持请求行锁：rerun 现在在 job-mutation 后撤销 reporting 行，
        # 扫描即锁会重新构成 AB-BA。孤儿行仍在选取时排除，避免挤占批额。
        candidates = conn.execute(
            "select r.*, hashtext('job-mutation:' || r.job_id)::int as job_lock_key"
            " from agent_execution_requests r"
            " where r.state in ('claimed', 'reporting') and r.heartbeat_at<%s"
            " and exists (select 1 from executor_leases l join node_runs nr on nr.id=l.node_run_id and nr.job_id=r.job_id"
            " and nr.node_key=r.node_key and nr.execution_generation=r.execution_generation where l.id = r.lease_id and l.execution_id=r.execution_id and l.job_id=r.job_id and l.node_key=r.node_key"
            " and l.node_run_id=r.node_run_id and l.execution_generation=r.execution_generation)"
            " order by heartbeat_at, execution_id limit %s",
            (cutoff, SWEEP_BATCH_LIMIT),
        ).fetchall()
        deferred, reclaims = 0, ReclaimTally(broker.requeue_limit)
        # EXEC-GENERATION-001 batch order: every row takes the job-mutation
        # advisory xact lock (never released early), so the sweep walks jobs
        # in the single global PURE (job lock key, job_id) order shared with
        # finish_many / try_claim_many / expire / recover and the agent claim
        # batch (claim_batch_tx._lock_order_sorted — same
        # hashtext('job-mutation:' || job_id)::int key; #1346 + #1378 codex P2:
        # no ws bucket — a bucketed order still walks a cross-workspace
        # collision-alias pair in opposite orders).
        ordered = sorted(candidates, key=lambda r: (int(r["job_lock_key"]), str(r["job_id"])))
        # #957: 先按同一全局序把本批涉及的 job 锁全部取到（每 job 一次，xact
        # 锁可重入、从不提前释放）。随后按 execution_id 锁请求行并重读全部
        # 判定字段；丢失候选说明心跳/rerun 已推进状态，本轮零副作用。
        for job_id in dict.fromkeys(str(r["job_id"]) for r in ordered):
            conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (f"job-mutation:{job_id}",))
        ordered = lock_current_candidates(conn, ordered, cutoff)
        # #566: expired claims on a Worker whose control plane is still
        # fresh are deferred (bounded), not expired — heartbeat starvation
        # is not Worker death.
        deferral = HeartbeatDeferral(conn, broker.lease_ttl_seconds, ordered)
        generations, lease_status = batch_reads(conn, ordered)
        for row in ordered:
            lease_id = row["lease_id"]
            node_run_id = row["node_run_id"]
            # 代次 CAS：请求落戳代次 != jobs 现值 = 该 claim 属于 reset 前的
            # 旧代次。lease 删除与 node_run 落库照常；job_nodes/jobs 回写跳过
            # （重置后的新代次行由新代次的调度负责）。
            generation_stale = generations.get(str(row["job_id"])) != int(
                row["execution_generation"]
            )
            status = lease_status.get(str(lease_id)) if lease_id is not None else None
            if status is not None and status != "active":
                # The result path already released this lease (finish
                # committed, mark_done lost the race or the process
                # crashed between the two commits) — the request is owned
                # by that path now. Close it so it cannot hold Worker
                # capacity as a claimed zombie; never requeue a
                # just-completed node.
                conn.execute(
                    "update agent_execution_requests set state='done',"
                    " finished_at=current_timestamp, manifest_json="
                    + MANIFEST_TRIM
                    + " where execution_id=%s and state in ('claimed', 'reporting')",
                    (row["execution_id"],),
                )
                released.append((str(row["worker_id"]), str(row["workspace_id"])))
                continue
            if status is None:
                continue
            if deferral.should_defer(row):
                deferred += 1
                continue
            # Sole lease-deletion path in the repo: audit the Worker-loss sweep.
            logger.warning(
                f"deleting expired agent lease {lease_id} exec={row['execution_id']}"
                f" job={row['job_id']} worker={row['worker_id']} attempt={row['attempt']}"
            )
            reclaims.note_expired(row, generation_stale)  # #681: worker-level burst tally
            # #957: lease 删除与 node_run 落库合为一条（数据修改 CTE 同语句必执行）。
            conn.execute(
                "with gone as (delete from executor_leases where id=%s)"
                " update node_runs set status='failed', finished_at=current_timestamp,"
                " error_message='Agent Worker heartbeat expired' where id=%s",
                (lease_id, node_run_id),
            )
            released.append((str(row["worker_id"]), str(row["workspace_id"])))
            if generation_stale:
                # 旧代次迟到清扫：lease/node_run 已在上面对账；job_nodes 是
                # 新代次重置后的行，绝不动。请求按 mutation 侧同语义取消——
                # 新代次的调度会重新入队，requeue 旧请求会双跑。
                logger.info(
                    "sweep cancelled stale-generation request: exec=%s job=%s node=%s"
                    " request_generation=%s",
                    row["execution_id"],
                    row["job_id"],
                    row["node_key"],
                    row["execution_generation"],
                )
                cancel_request(conn, row["execution_id"])
                continue
            if int(row["attempt"]) <= broker.requeue_limit:
                reset = conn.execute(
                    "update job_nodes set status='pending', started_at=null,"
                    " finished_at=null, error_message=''"
                    " where job_id=%s and node_key=%s and status in ('running', 'failed')",
                    (row["job_id"], row["node_key"]),
                )
                if reset.rowcount == 0:
                    # Node reached a terminal state outside the broker;
                    # requeueing would double-execute it.
                    cancel_request(conn, row["execution_id"])
                    continue
                # Shard-aware requeue (#389 review P1-1): reset the bound
                # node_shards row in the same transaction (sharding_requeue)
                # — a stranded 'running' row would make every later claim
                # reject the shard forever.
                reset_shard_for_requeue(conn, row["job_id"], row["node_key"], row["execution_id"])
                conn.execute(
                    "update agent_execution_requests set state='queued', worker_id=null,"
                    " lease_id=null, node_run_id=null, claimed_at=null, heartbeat_at=null"
                    " where execution_id=%s",
                    (row["execution_id"],),
                )
                requeued.append(str(row["execution_id"]))
            else:
                error_message = (
                    "Agent Worker heartbeat expired; requeue limit exceeded"
                    f" (execution={row['execution_id']} worker={row['worker_id']}"
                    f" attempt={row['attempt']} limit={broker.requeue_limit})"
                )
                outcome = {"status": "failed", "exit_code": 1, "error_message": error_message}
                conn.execute(_SWEEP_DONE_SQL, (json.dumps(outcome), row["execution_id"]))
                # Shard-aware terminal path (#389 review P1-1): fail the
                # stranded shard through the aggregate (sharding_requeue) —
                # on_shard_finished decides whether the whole node fails.
                fail_shard_for_dead_execution(
                    conn, row["job_id"], row["node_key"], row["execution_id"], error_message
                )
                # #943: guard like the requeue branch — only a node still
                # in flight is failed; one that reached a terminal state
                # outside the broker keeps it. Job status is re-derived
                # (sync_job_status), never written directly.
                failed_node = conn.execute(
                    "update job_nodes set status='failed', finished_at=current_timestamp,"
                    " error_message=%s where job_id=%s and node_key=%s and status='running'",
                    (outcome["error_message"], row["job_id"], row["node_key"]),
                )
                if failed_node.rowcount:
                    sync_job_status(conn, str(row["job_id"]))
        deferral.prune_log_buckets()
    reclaims.report(deferral, requeued)  # post-commit: a rolled-back sweep reports nothing
    for worker_id, workspace_id in released:
        broker._notify_worker_released(worker_id, workspace_id)
    from server.app.services.runtime_profile import profile

    if requeued:
        # Runtime profile (#359): requeue-rate gauge (lease/worker-loss
        # signal the classifier pairs with heartbeat latency).
        profile.note_execution_requeued(len(requeued))
    # Force-closed rows (requeue limit exceeded) are terminal executions too:
    # the done-rate gauge must not undercount exactly when workers are lost
    # en masse (independent-review P2 on #367). Deferred rows (#566) are
    # neither requeued nor done — the execution still lives.
    done = len(ordered) - len(requeued) - deferred
    if done > 0:
        profile.note_execution_done(done)
    return requeued
