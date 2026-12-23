from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from server.app.jobs.queries.job_labels import add_label_filter, job_label_facets
from server.app.jobs.queries.job_visibility import user_visible_workspace_where

if TYPE_CHECKING:
    from server.app.jobs import JobQueries

# Mirrors the frontend normalizeJobStatus folding: any status outside the
# known non-pending set (queued or anything unknown) is surfaced as "pending".
_NON_PENDING_STATUSES = ("running", "completed", "failed", "paused", "awaiting_approval")

_STATUS_BUCKET_SQL = (
    "case when status in ('running', 'completed', 'failed', 'paused', 'awaiting_approval')"
    " then status else 'pending' end"
)

# Active-node semantics mirror JobQueryService._job_summary (#1277): a running
# node is active; otherwise the first node in scheduler-priority order
# failed → awaiting_approval → ready (failed outranks a parked approval gate,
# matching summarize_job_status). The within-priority tie-break is job_nodes.id
# on both sides (#1294): the SQL cannot reproduce the DAG topological rank
# (edges are not relational), so the summary adopts id order, keeping the
# ?active_node_key= filter, facet node_counts and list rows consistent.
_ACTIVE_NODE_CLAUSE = """
(exists (
  select 1 from job_nodes jn
  where jn.job_id = jobs.id and jn.status = 'running' and jn.node_key = %s
) or (
  not exists (
    select 1 from job_nodes jn2
    where jn2.job_id = jobs.id and jn2.status = 'running'
  )
  and %s = (
    select jn3.node_key from job_nodes jn3
    where jn3.job_id = jobs.id and jn3.status in ('failed', 'awaiting_approval', 'ready')
    order by case jn3.status when 'failed' then 0 when 'awaiting_approval' then 1 else 2 end,
      jn3.id
    limit 1
  )
))
"""


@dataclass(frozen=True)
class JobListFilter:
    status: str | None = None
    search: str | None = None
    workflow_version: int | None = None
    workflow_version_none: bool = False
    active_node_key: str | None = None
    packed: int | None = None
    paused: bool | None = None
    # #626 codex3 P1: scope a page/facet slice to ONE run. The intake
    # channel's callers need "my run's job statuses" (a run may carry
    # thousands of items); None (the default) keeps the unscoped semantics of
    # every existing caller. #735 review P2: the routes reject the '' form
    # with 422 (it would scope to legacy run-less rows, never what a caller
    # means); an internal caller passing '' still filters literally.
    run_id: str | None = None
    label: str | None = None


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def filter_clauses(f: JobListFilter) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if f.status:
        if f.status == "pending":
            clauses.append(
                "status not in ('running', 'completed', 'failed', 'paused', 'awaiting_approval')"
            )
        else:
            clauses.append("status = %s")
            params.append(f.status)
    if f.search:
        term = f"%{_escape_like(f.search.strip())}%"
        clauses.append(
            "(jobs.id ilike %s escape '\\' or source_id ilike %s escape '\\'"
            " or run_id ilike %s escape '\\' or title ilike %s escape '\\')"
        )
        params.extend([term, term, term, term])
    if f.workflow_version is not None:
        clauses.append("workflow_version = %s")
        params.append(f.workflow_version)
    elif f.workflow_version_none:
        clauses.append("workflow_version is null")
    if f.active_node_key:
        clauses.append(_ACTIVE_NODE_CLAUSE)
        params.extend([f.active_node_key, f.active_node_key])
    if f.packed is not None:
        clauses.append("packed = %s")
        params.append(f.packed)
    if f.paused is not None:
        clauses.append("execution_paused = %s")
        params.append(1 if f.paused else 0)
    if f.run_id is not None:
        clauses.append("run_id = %s")
        params.append(f.run_id)
    return add_label_filter(f.label, clauses, params)


def _where(workspace_id: str, f: JobListFilter) -> tuple[str, list[Any]]:
    clauses, params = filter_clauses(f)
    where = user_visible_workspace_where(clauses)
    return where, [workspace_id, *params]


def count_jobs_filtered(job_db: JobQueries, workspace_id: str, f: JobListFilter) -> int:
    where, params = _where(workspace_id, f)
    with job_db._connect_read() as conn:
        row = conn.execute(f"select count(*) as cnt from jobs{where}", params).fetchone()
    return int(row["cnt"]) if row is not None else 0


def _grouped_counts(conn: Any, expression: str, where: str, params: list[Any]) -> dict[Any, int]:
    rows = conn.execute(
        f"select {expression} as bucket, count(*) as cnt from jobs{where} group by 1", params
    )
    return {row["bucket"]: int(row["cnt"]) for row in rows}


def job_facets(
    job_db: JobQueries, workspace_id: str, f: JobListFilter, *, include_label_colors: bool = False
) -> dict[str, Any]:
    """Facet counts with exclude-own-dimension semantics.

    Each dimension's counts apply every filter except that dimension's own,
    matching the frontend's facet ``exclude`` behavior. ``version_counts``
    keeps the null version under the ``None`` key and ``node_counts`` keeps
    jobs without an active node (no running/failed/awaiting_approval/ready
    node) under the ``None`` key; serialization to response keys happens in
    the service layer.
    """
    # #957: one read connection for every facet statement, and the filtered
    # total shares one scan with the node dimension's base count (every filter
    # except active_node_key): the active-node predicate rides a FILTER
    # aggregate instead of a second count, and with no active_node_key the
    # two counts are the same number. Every facet statement shares this one
    # read connection, including the label dimension.
    node_where, node_params = _where(workspace_id, replace(f, active_node_key=None))
    with job_db._connect_read() as conn:
        if f.active_node_key:
            row = conn.execute(
                f"select count(*) filter (where {_ACTIVE_NODE_CLAUSE}) as total,"
                f" count(*) as node_base from jobs{node_where}",
                [f.active_node_key, f.active_node_key, *node_params],
            ).fetchone()
        else:
            row = conn.execute(
                f"select count(*) as total, count(*) as node_base from jobs{node_where}",
                node_params,
            ).fetchone()
        # An aggregate without GROUP BY always yields exactly one row.
        total, node_base = (int(row["total"]), int(row["node_base"])) if row else (0, 0)

        status_where, status_params = _where(workspace_id, replace(f, status=None))
        status_counts = _grouped_counts(conn, _STATUS_BUCKET_SQL, status_where, status_params)

        version_where, version_params = _where(
            workspace_id, replace(f, workflow_version=None, workflow_version_none=False)
        )
        version_counts = _grouped_counts(conn, "workflow_version", version_where, version_params)

        label_counts, label_colors = job_label_facets(
            conn, *_where(workspace_id, replace(f, label=None))
        )

        # Resolve the active node from the job_nodes side: active-status rows
        # are a tiny subset, so a per-job lateral over every filtered job is
        # needlessly expensive at 10万+ job scale (30s on a 259k-job workspace).
        # distinct-on ordering keeps the _ACTIVE_NODE_CLAUSE / _job_summary
        # semantics (#1277): first running node by id, else failed →
        # awaiting_approval → ready (scheduler priority, first by id each).
        rows = conn.execute(
            "with picked as ("
            "select distinct on (job_id) job_id, node_key"
            " from job_nodes"
            " where status in ('running', 'failed', 'awaiting_approval', 'ready')"
            " order by job_id, case status when 'running' then 0 when 'failed' then 1"
            " when 'awaiting_approval' then 2 else 3 end, id"
            ")"
            " select p.node_key as active_node_key, count(*) as cnt"
            " from picked p join jobs on jobs.id = p.job_id"
            f"{node_where}"
            " group by 1",
            node_params,
        )
        node_counts = {row["active_node_key"]: int(row["cnt"]) for row in rows}
    # Jobs without any active-status node fall into the None bucket; derive it
    # from the node dimension's base count instead of scanning every job.
    no_node = node_base - sum(node_counts.values())
    if no_node:
        node_counts[None] = no_node

    result = {
        "total": total,
        "status_counts": status_counts,
        "version_counts": version_counts,
        "node_counts": node_counts,
        "label_counts": label_counts,
    }
    if include_label_colors:
        result["label_colors"] = label_colors
    return result
