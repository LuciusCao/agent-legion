"""Atomic claim + manifest + finish for an already verified memo-hit copy.

The externally visible transition is pending(G) -> completed(G), or no change.
Target ETags are revalidated under code-pool -> artifact-authority(target keys,
sorted) -> job-mutation locks, so GC cannot delete a verified-but-unpublished
object between copy and registration. There is no committed
registered-without-completed state. False alone means definitely unpublished;
exceptions retain keys until read-only reconciliation classifies the outcome.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.app.db.transaction import write_transaction
from server.app.executors._artifact_promotion import register_rows_guarded
from server.app.executors._lease_claims import claim_lease
from server.app.executors._lease_lifecycle import finish_lease
from server.app.executors._lease_memo_hit_target import lock_and_revalidate_memo_targets
from server.app.executors.models import ExecutionResult, LeaseClaimRequest

if TYPE_CHECKING:
    from server.app.executors.leases import ExecutorLeaseRepository


class MemoHitCompletionRejected(RuntimeError):
    pass


def complete_memo_hit(
    repo: ExecutorLeaseRepository,
    request: LeaseClaimRequest,
    rows: tuple[dict[str, Any], ...],
    storage: Any,
) -> bool:
    """Publish every target row and the node completion in one transaction.

    Object bytes were copied and verified before this transaction. Pre-commit
    DB or generation-gate failures roll back the claim, manifest and completion.
    False is the only definitely-unpublished verdict. Exceptions, including
    commit/ack or post-commit broadcast failures, leave target keys untouched:
    the caller must preserve them because full authority may have committed.
    """
    if not request.memo_hit:
        raise ValueError("complete_memo_hit requires a memo-hit claim request")
    with write_transaction(repo.path) as conn:
        lock_and_revalidate_memo_targets(conn, request, rows, storage)
        claimed = claim_lease(conn, request, repo.data_dir)
        if claimed is None:
            return False
        registered, _guard = register_rows_guarded(
            conn,
            list(rows),
            job_id=request.job_id,
            lease_id=claimed.lease_id,
        )
        if registered is None or len(registered) != len(rows):
            raise MemoHitCompletionRejected("memo hit artifact gate rejected the target generation")
        verdict = finish_lease(
            conn,
            claimed.lease_id,
            ExecutionResult(
                status="completed",
                exit_code=0,
                log_path=str(request.log_path),
                produced_artifacts=tuple(str(row["name"]) for row in rows),
                runner="memo_hit",
            ),
            repo.data_dir,
        )
        if not verdict.applied or verdict.generation_stale:
            raise MemoHitCompletionRejected("memo hit finish rejected the target generation")
    repo._broadcast_job_update(request.job_id)
    return True
