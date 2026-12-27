"""Capacity checks for the code-pool claim path.

Split out of ``_lease_claims.py`` (file budget): the workspace node-limit
validation plus the global/node lease counts that gate every claim.
"""

from __future__ import annotations

from server.app.db.connection import DatabaseConnection
from server.app.executors.models import CODE_LEASE_FORMS_PREDICATE, LeaseClaimRequest


def check_claim_capacity(
    conn: DatabaseConnection,
    request: LeaseClaimRequest,
    now_str: str,
    *,
    enforce_capacity: bool = True,
) -> bool:
    """Validate the node limit and count active leases; False = no capacity.

    Raises ValueError for limit configuration mismatches (dispatch-time
    contract violations, surfaced as claim rejection upstream).

    Counting scope (#1167 口径表; local path aligned in #1171): the
    node-level count below filters to the code lease forms via the shared
    ``CODE_LEASE_FORMS_PREDICATE`` — the local pool's ``executor_id='code'``
    plus remote code claims' ``agent:code:%``. A live ``agent:<id>`` lease on
    a node_key that turned agent→code across revisions is agent-lane
    execution, not code-pool concurrency, and no longer blocks this claim
    (pre-#1171 it counted — conservative skip-and-retry on mixed node keys,
    never over-admitting). The remote gate (``claim_node_limit``) uses the
    same predicate.
    """
    if request.local_node_limit is not None:
        # #211 Phase 3 (read-layer binding): predicates key on
        # (workspace_id, node_key) — workflow_key equals the workspace id on
        # every row (v62 binding, aligned by v68).
        limit_row = conn.execute(
            """
            select concurrency_limit
            from workspace_node_limits
            where workspace_id=%s and node_key=%s
            """,
            (request.workspace_id, request.node_key),
        ).fetchone()
        if limit_row is None:
            raise ValueError(
                f"No local node limit for {request.node_key} in {request.workspace_id}/{request.workflow_key}"
            )
        if limit_row["concurrency_limit"] != request.local_node_limit:
            raise ValueError(
                f"Local node limit mismatch for {request.node_key}: "
                f"persisted {limit_row['concurrency_limit']} vs requested {request.local_node_limit}"
            )

    if not enforce_capacity:
        return True

    global_count_row = conn.execute(
        """
        select count(*) as cnt
        from executor_leases
        where executor_id=%s and status='active' and expires_at>%s
        """,
        (request.executor_id, now_str),
    ).fetchone()
    global_count = int(global_count_row["cnt"]) if global_count_row is not None else 0
    if global_count >= request.global_capacity:
        return False

    if request.local_node_limit is not None:
        node_count_row = conn.execute(
            "select count(*) as cnt from executor_leases"
            " where workspace_id=%s and node_key=%s and status='active' and expires_at>%s"
            f" and {CODE_LEASE_FORMS_PREDICATE}",
            (request.workspace_id, request.node_key, now_str),
        ).fetchone()
        node_count = int(node_count_row["cnt"]) if node_count_row is not None else 0
        if node_count >= request.local_node_limit:
            return False

    return True
