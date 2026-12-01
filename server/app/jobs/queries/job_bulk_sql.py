"""SQL constants and lock/insert statement helpers for job_bulk (#448/#467).

Split out of ``job_bulk.py`` for the file-size budget (same precedent as
``batch_queue_sql.py``).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

# Statement batch for bulk IN reads / unnest INSERTs (#448/#712). 1000 = the
# pre-chunking statement batch. create_jobs_bulk commits in smaller
# CREATE_CHUNK_ROWS transactions (below); a mid-run failure leaves whole
# committed chunks behind (see create_jobs_bulk).
CHUNK_ROWS = 1000

# Commit chunk of create_jobs_bulk (#1243 codex R2). Each creating chunk holds
# one job-mutation advisory xact lock per job until COMMIT (#1083), and xact
# locks cannot be released early, so the lock batch IS the commit chunk.
# Advisory locks never take the per-backend fast path: they live in the shared
# lock table, sized max_locks_per_transaction × (max_connections +
# max_prepared_transactions) = 64 × 100 = 6400 entries at PostgreSQL defaults
# and shared by every session. 250 keeps one full chunk under 4% of that
# (≈25 concurrent full chunks before the table alone is exhausted, vs ≈6 at
# 1000); the cost is one INSERT statement / trigger firing per 250 rows
# instead of per 1000 — still set-based (#448).
CREATE_CHUNK_ROWS = 250


def id_chunks(ids: Iterable[Any]) -> Iterator[list[str]]:
    """Distinct ids (first-seen order, stringified) in ≤CHUNK_ROWS slices.

    Bulk ``id in (...)`` reads iterate these so no statement carries a giant
    parameter list (#712); de-duplication keeps an id from landing in two
    chunks, so callers that group rows per id never see a row twice.
    """
    distinct = list(dict.fromkeys(str(value) for value in ids))
    for start in range(0, len(distinct), CHUNK_ROWS):
        yield distinct[start : start + CHUNK_ROWS]


MATERIAL_LOCK_IN_SQL = (
    "select id from materials where workspace_id=%s and id in ({ids}) order by id for key share"
)
BUNDLE_LOCK_IN_SQL = (
    "select id from material_bundles where workspace_id=%s and id in ({ids})"
    " order by id for key share"
)

# Set-based bulk INSERT (#448): one unnest statement per batch (executemany's
# N statements fired the v77 trigger per row); each column list is ONE array
# parameter, so the extended-protocol parameter limit is never in play.
# #735 review P1 (run-ownership race): the ON CONFLICT update arm carries an
# ownership clause — it fires for rows THIS run already owns (same-run
# resubmit/resume: the new freeze applies, RUN-FREEZE-001) and for legacy
# run-less rows (run_id='', pre-run-binding era: adoption keeps the stored
# storage_dir, pinned by test_job_storage_layout; such rows are committed and
# visible to the dedup probe, so they never sit in a race window). A
# conflicting row owned by a DIFFERENT concrete run (two concurrent
# submissions racing the same item past the dedup probe) is skipped
# atomically by the speculative-insert arbitration instead of being stolen
# from its run: first writer wins, and ownership once acquired can never be
# re-bound away, so a create response's job_ids can never go stale against
# GET /jobs?run_id=. RETURNING drops skipped ids — the caller derives its
# owned-id list from what the write actually acquired, never from the
# pre-insert candidate list. A run_batches planning_run_id instead freezes
# until_node/target_node_key in the same INSERT, before scheduling.
JOBS_BULK_INSERT_SQL = """
insert into jobs(
  id, workspace_id, source_type, source_id, run_id, title, storage_dir, stem, workflow_revision_id, workflow_version, workflow_definition_hash, workflow_definition_snapshot_json, input_json, frozen_config_json, execution_mode, target_node_key
)
select t.*, case when rb.run_id is not null then 'until_node' else 'full' end, rb.target_spec_json::jsonb->'run_expansion'->>'node'
from unnest(
  %s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::text[],
  %s::text[], %s::text[], %s::int[], %s::text[], %s::text[], %s::text[], %s::text[]
) as t(
  id, workspace_id, source_type, source_id, run_id, title, storage_dir, stem, workflow_revision_id, workflow_version, workflow_definition_hash, workflow_definition_snapshot_json, input_json, frozen_config_json
)
left join run_batches rb on rb.planning_run_id=t.run_id and rb.target_spec_json::jsonb->>'phase'='planning'
on conflict(id) do update set
  title=excluded.title, stem=excluded.stem, run_id=excluded.run_id,
  input_json=excluded.input_json, frozen_config_json=excluded.frozen_config_json, execution_mode=excluded.execution_mode, target_node_key=excluded.target_node_key, updated_at=current_timestamp
  where jobs.run_id = excluded.run_id or jobs.run_id = ''
returning id
"""

JOB_NODES_BULK_INSERT_SQL = """
insert into job_nodes(job_id, node_key, status, created_at, needs_capacity)
select c, k, 'pending', current_timestamp, n
from unnest(%s::text[], %s::text[], %s::boolean[]) as t(c, k, n)
on conflict(job_id, node_key) do nothing
"""


def insert_jobs_batched(conn: Any, rows: list[tuple[Any, ...]]) -> set[str]:
    """Insert one batch; return the ids this statement actually OWNS now.

    The RETURNING projection is the ownership truth (#735): freshly inserted
    ids plus same-run resubmit updates — a row the ownership clause skipped
    (claimed by a concurrent run) is absent.
    """
    # list per column (not tuple): psycopg adapts a tuple as one record value
    # and a list as a 1-D array — unnest needs the arrays (same arity rows,
    # so the strict zip cannot fail).
    owned: set[str] = set()
    for start in range(0, len(rows), CHUNK_ROWS):
        chunk = rows[start : start + CHUNK_ROWS]
        returned = conn.execute(
            JOBS_BULK_INSERT_SQL, [list(column) for column in zip(*chunk, strict=True)]
        ).fetchall()
        owned.update(str(row["id"]) for row in returned)
    return owned


def insert_job_nodes_batched(conn: Any, rows: list[tuple[str, str, bool]]) -> None:
    for start in range(0, len(rows), CHUNK_ROWS):
        chunk = rows[start : start + CHUNK_ROWS]
        columns = [list(column) for column in zip(*chunk, strict=True)]
        conn.execute(JOB_NODES_BULK_INSERT_SQL, columns)


LOCK_JOB_MUTATIONS_SQL = """
select pg_advisory_xact_lock(hashtext('job-mutation:' || t.id))
from unnest(%s::text[]) as t(id)
order by hashtext('job-mutation:' || t.id), t.id
"""


def lock_job_mutations_sorted(conn: Any, job_ids: Iterable[str]) -> None:
    """Take ``job-mutation:<id>`` for every id, in lock-key order, held to COMMIT (#1083).

    Job creation joins the EXEC-GENERATION-001 lock domain so the deletion
    cleanup's "row absent under the lock → rename into .trash" step is atomic
    against a same-id recreate: the creator takes the lock BEFORE its mkdir
    and upsert, so it either committed its row before the cleanup's recheck
    (cleanup skips) or waits until the rename is done (mkdir lands on an
    empty path). Callers take it before any row lock in the creating
    transaction — level 2 of the global lock order, ahead of the chunk's
    material/bundle FOR KEY SHARE probes and the jobs upsert.

    The global batch order is the PURE ``(hashtext('job-mutation:' || id),
    id)`` order — #1346 + #1378 codex P2: the lock resource is the 32-bit
    ``hashtext`` of the key, not the id text, and there is no ws bucket —
    any prefix (workspace or otherwise) still lets a collision-alias pair
    (W1's K1 and W2's K1 are the SAME lock) be walked in opposite orders by
    two cross-workspace batches. Ordering by the ACTUAL advisory key (id
    only as the same-key tiebreak) is the one total order every path shares;
    every creating call is single-workspace anyway, so the SQL's
    ``(hashtext, id)`` order IS the global order — a create chunk never
    walks two jobs opposite to finish_many / claim batches / sweeps. Precondition: no id may
    name an existing job of ANOTHER workspace. Structurally true for new ids
    since #1255 (injective encoding — a cross-workspace coincidence would
    need a pre-v62 legacy row whose workspace/workflow id carries ``~``,
    which the v62 workspace-id contract forbids); bulk callers still reject
    every committed collision first (``verify_chunk_identities``, #1243) as
    the integrity guard for that legacy residue.

    One round trip (#1243 codex R2): the ORDER BY is on the actual lock key,
    so the plan carries a Sort — correctness needs the volatile
    ``pg_advisory_xact_lock`` evaluated ABOVE it (acquisition follows the
    sorted order). PostgreSQL ≥ 9.6 keeps volatile target-list expressions
    out of the sort input (``make_sort_input_target``): the lock is computed
    per output row of the Sort, in ``(hashtext, id)`` order. Pinned by an
    EXPLAIN test (a Sort on the lock key MUST sit below the lock-evaluating
    node) and by the pg_locks ordering / colliding-quadruple deadlock tests.
    """
    deduped = sorted(set(job_ids))
    if deduped:
        conn.execute(LOCK_JOB_MUTATIONS_SQL, (deduped,)).fetchall()


def lock_rows_for_key_share(
    conn: Any, sql_template: str, ids: list[str], workspace_id: str, *, kind: str
) -> None:
    """FOR KEY SHARE-lock a chunk's referenced rows, inside that chunk's own
    transaction and before its INSERT (per-chunk lock-before-insert, review
    P1-1; the lock is released by that chunk's commit — the next chunk
    re-probes its own refs).

    Delete orderings against a chunk, all safe: (a) committed before the
    probe → row missing → ValueError → the run service's partial-failure
    path — no job references a deleted row; (b) holding FOR UPDATE → the
    probe blocks, then sees (a); (c) probe locks first → the delete blocks
    until the chunk commits, then its reference check rejects it (409).
    ORDER BY id keeps multi-row acquisition deterministic (protects bulk
    FOR UPDATE deleters from lock inversion); cross-run FOR KEY SHARE probes
    are mutually compatible — no cross-run deadlock surface.
    """
    for start in range(0, len(ids), CHUNK_ROWS):
        chunk = ids[start : start + CHUNK_ROWS]
        placeholders = ",".join("%s" for _ in chunk)
        rows = conn.execute(
            sql_template.format(ids=placeholders), [workspace_id, *chunk]
        ).fetchall()
        if len(rows) != len(set(chunk)):
            found = {str(row["id"]) for row in rows}
            missing = sorted(set(chunk) - found)
            raise ValueError(f"{kind} not found: {', '.join(missing[:3])}")
