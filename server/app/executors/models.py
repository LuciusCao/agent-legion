from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

ExecutionStatus = Literal["completed", "failed", "cancelled"]

# Single implicit code pool (P-0.5): every non-Agent-routed node claims and
# runs under this executor id. The executor_leases.executor_id column keeps
# its historical values; new rows always carry this constant.
CODE_EXECUTOR_ID = "code"

# Node-limit counting predicate (#1167 口径表, #1171 三处消费点对齐): only
# the code lease FORMS count against a node's concurrency limit — the local
# pool's 'code' (_lease_claims.claim_lease) and remote code claims'
# 'agent:code:%' (claim_promote / code_dispatch write the same shape). A
# non-code 'agent:<id>' lease is agent-lane execution, never code-pool
# concurrency: on a node_key that turned agent→code across revisions, the old
# agent run must not consume the new code node's limit. The %% is the psycopg
# paramstyle escape for a literal %. Consumers: agent_broker.claim_node_limit
# (remote claim gate), executors._lease_claim_limits (local claim gate),
# executors.scheduling.capacity (scheduler hint snapshot).
CODE_LEASE_FORMS_PREDICATE = "(executor_id='code' or executor_id like 'agent:code:%%')"


@dataclass(frozen=True)
class ExecutionContext:
    execution_id: str
    lease_id: str
    node_run_id: int
    executor_id: str
    workspace_id: str
    job_id: str
    workflow_key: str
    node_key: str
    capability: str
    workspace: Mapping[str, object]
    job: Mapping[str, object]
    job_dir: Path
    log_path: Path
    inputs: tuple[str, ...]
    expected_outputs: tuple[str, ...]
    runtime: Mapping[str, object] = field(default_factory=dict)
    # Effective node config resolved at dispatch (spec D15); empty for
    # executors whose capability declares no config_schema.
    node_config: Mapping[str, Any] = field(default_factory=dict)
    # Custom node code text resolved at dispatch (EXEC-CODE-002); None means
    # the builtin repo-tracked implementation. The code text rides the context
    # (instead of a DB reference the child would re-resolve) so the isolated
    # child process needs no DB access for code loading — the parent already
    # does the per-dispatch DB reads for secrets, so this adds no extra round
    # trip. This deviates from design §5's "DB read inside the child" for that
    # simplicity reason.
    node_code: str | None = None


@dataclass(frozen=True)
class ExecutionResult:
    status: ExecutionStatus
    exit_code: int
    error_message: str = ""
    command: tuple[str, ...] = ()
    log_path: str = ""
    run_dir: str = ""
    session_dir: str = ""
    session_reference: str = ""
    skill_version: str = ""
    # #410 (schema v75): the dispatched skill key this run executed (manifest
    # pin ``skill``). Mirrors skill_version onto node_runs so the studio
    # latest-run echo can filter by binding — version's ref prefix is not the
    # skill key. Empty on failure results built before dispatch resolution.
    skill: str = ""
    produced_artifacts: tuple[str, ...] = ()
    runner: str = ""
    # Explicit failure classification; the lease finish path falls back to
    # rule-based classification when these are empty.
    failure_category: str = ""
    failure_detail: str = ""
    # Shard executions return their per-shard output payload here; the lease
    # finish path persists it into node_shards.output_json for reduce fan-in.
    output_json: str = ""
    # #759 review P1-1: (target, source) absolute-path file moves the finish
    # transaction promotes into place ONLY when the lease still owns the
    # current generation — the Worker result archive is unpacked into a
    # staging dir first, so a stale (post-reset) completion can neither
    # overwrite the new generation's job_dir inputs nor plant its events
    # log. Empty for every caller outside the Worker completion path.
    staged_file_moves: tuple[tuple[str, str], ...] = ()
    # Dispatch/execution-frozen input identities; finish never re-reads input bytes.
    node_memo_input_refs: tuple[tuple[str, str], ...] = ()


class MemoHitTargetUnavailable(RuntimeError):
    """Definite pre-claim target HEAD/existence/ETag rejection."""


@dataclass(frozen=True)
class FinishVerdict:
    """finish_lease 的判定结果（#759 review P2）。

    ``applied``：lease 仍是 active 且收尾已提交（沿用旧 bool 返回值语义）。
    ``generation_stale``：本次是 reset 后的迟到 finish——job_nodes 翻转与
    staged 文件提升已被跳过，调用方（两条 finish 路径的 events 后处理）
    必须据此跳过 token capture / PI compression：run_dir 路径跨代次复用，
    旧代次 run 解析到的 events.jsonl 可能属于新代次的 run（错归属 + 截断）。
    """

    applied: bool
    generation_stale: bool = False


@dataclass(frozen=True)
class LeaseClaimRequest:
    # executor_id is always CODE_EXECUTOR_ID (single code pool, P-0.5);
    # global_capacity is filled server-side from the instance settings
    # code_capacity, never chosen by the caller.
    executor_id: str
    global_capacity: int
    workspace_id: str
    job_id: str
    workflow_key: str
    node_key: str
    capability: str
    local_node_limit: int | None
    lease_ttl_seconds: int
    log_path: str
    execution_mode: Literal["full", "until_node"] = "full"
    target_node_key: str | None = None
    allowed_node_keys: tuple[str, ...] = ()
    shard_index: int | None = None
    # Non-secret resolved node config at dispatch (CONFIG-RUNTIME-MUTABLE-001
    # audit); persisted onto the node_runs row created by the claim.
    config_snapshot_json: str = ""
    # Implementation identity at dispatch (schema v85, #645): sha256 of the
    # node_code text the claim will execute ('' when the code is unavailable
    # — fail_node_config intercepts that earlier, so '' is an unprovable
    # corner, never a silent mismatch). Same column and caliber as
    # agent_execution_requests.agent_definition_hash, mirrored onto the
    # node_runs row so the inherit upgrade can prove local-pool executions.
    agent_definition_hash: str = ""
    # Expected jobs.execution_generation at claim time (EXEC-GENERATION-001):
    # the claim transaction CAS-checks it against the jobs row under the
    # job-mutation advisory lock and refuses the claim on mismatch
    # (fail-closed). Production constructors must pass the real epoch read at
    # evaluation time; 0 only matches jobs that were never reset.
    execution_generation: int = 0
    # Atomic memo hits retain the lease/generation gates but do not consume
    # sandbox/Worker execution capacity; the lease starts and finishes in one
    # transaction and is never visible as active outside it.
    memo_hit: bool = False
    # Target HEAD ETags retained by the verified copy and revalidated under
    # artifact-authority locks before any target manifest/execution write.
    memo_target_etags: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConfigurationFailureRequest:
    workspace_id: str
    job_id: str
    workflow_key: str
    node_key: str
    capability: str
    log_path: str
    # Expected jobs.execution_generation at evaluation time
    # (EXEC-GENERATION-001): the record transaction CAS-checks it under the
    # job-mutation advisory lock and skips the fail on mismatch — the node
    # stays pending for the next pass to re-evaluate against the new epoch.
    execution_generation: int = 0


@dataclass(frozen=True)
class ClaimedExecution:
    lease_id: str
    execution_id: str
    node_run_id: int
    executor_id: str
    workspace_id: str
    job_id: str
    workflow_key: str
    node_key: str
    capability: str
    log_path: str
    shard_index: int | None = None
