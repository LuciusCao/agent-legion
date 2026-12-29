"""Target-key locking and pre-claim HEAD/ETag revalidation for memo hits."""

from __future__ import annotations

from typing import Any

from server.app.db.connection import DatabaseConnection
from server.app.executors._artifact_promotion import _lock_authority_keys_tx
from server.app.executors.models import LeaseClaimRequest, MemoHitTargetUnavailable


def lock_and_revalidate_memo_targets(
    conn: DatabaseConnection,
    request: LeaseClaimRequest,
    rows: tuple[dict[str, Any], ...],
    storage: Any,
) -> None:
    """Serialize with guarded GC before any target execution write."""
    target_keys = [str(row["storage_key"]) for row in rows]
    target_etags = request.memo_target_etags
    if (
        len(target_keys) != len(rows)
        or len(target_etags) != len(rows)
        or any(not etag for etag in target_etags)
    ):
        raise ValueError("memo hit target keys and verification ETags must be complete")
    conn.execute("select pg_advisory_xact_lock(hashtext(%s))", ("code-pool",))
    _lock_authority_keys_tx(conn, sorted(target_keys))
    for row, expected_etag in zip(rows, target_etags, strict=True):
        try:
            head = storage.head_object(str(row["storage_key"]))
        except Exception as exc:
            # #204 broad-except audit: target HEAD is still pre-claim; S3
            # failures and missing/changed objects share one definite
            # pre-publication rejection, never a later execution fallback.
            raise MemoHitTargetUnavailable("memo hit target HEAD failed") from exc
        if head is None or head.size_bytes != int(row["size_bytes"]) or head.etag != expected_etag:
            raise MemoHitTargetUnavailable("memo hit target changed before publication")
