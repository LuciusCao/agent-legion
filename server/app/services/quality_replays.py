"""Quality replays (schema v29): re-run one sampled node on frozen inputs.

A replay builds an isolated copy job from the original job's frozen workflow
snapshot: the target node's input files are restored from the authority object
when their local cache is missing, then copied into the copy's job directory;
upstream nodes are marked completed, downstream nodes
not_applicable, so only the target node is ever scheduled and the copy
converges to ``completed`` once the target finishes. The original job's
artifacts and state are never touched.

Agent nodes replay with an execution profile chosen by workflow revision
(or the current Studio draft) — #1079 / #440 D6, ``quality_replay_profiles``:
the profile is transplanted into the copy job's snapshot and the copy run
freezes ``node_profiles[node_key] = {revision_id, node_key, profile_hash}``,
re-verified at claim. Creating legacy Agent-version replays is retired (#936):
legacy (not inlined) snapshot nodes must choose a self-contained profile.
Existing runs keep their Agent-version pins (``agent_versions``), honored at
dispatch through ``resolve_dispatch_agent_profile`` (#932). Code nodes replay
as-is.

Replay status is reconciled lazily from the copy job's node row on read —
no hook into the completion path.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from server.app.db.connection import DatabaseConnection
from server.app.jobs import JobQueries
from server.app.scheduler_wakeup import notify_schedulable_work
from server.app.services.artifact_store import ArtifactStore
from server.app.services.job_errors import (
    ConflictError,
    InvalidOperationError,
    JobServiceError,
    NotFoundError,
)
from server.app.services.quality_artifact_contents import artifact_contents
from server.app.services.quality_replay_profiles import ReplayProfileResolver
from server.app.services.quality_replay_setup import QualityReplaySetup
from server.app.services.workflow_revision_format import definition_from_job_snapshot

logger = logging.getLogger(__name__)

_TERMINAL_STATUSES = ("succeeded", "failed")
_LEGACY_REPLAY_RETIRED = (
    "legacy Agent-version replay creation is retired (#936); choose revision_id"
    " or use_draft with a self-contained agent execution profile"
)

_REPLAY_COLUMNS = (
    "id, item_id, agent_id, agent_version, replay_job_id, status,"
    " error_message, created_by, created_at, finished_at"
)


class QualityReplayService:
    def __init__(
        self,
        job_db: JobQueries,
        artifact_store: ArtifactStore | None = None,
        object_store: Any = None,
    ) -> None:
        self.job_db = job_db
        self.artifact_store = artifact_store
        self.object_store = object_store

    def create_replay(
        self,
        workspace_id: str,
        item_id: str,
        *,
        agent_version: int | None = None,
        revision_id: str | None = None,
        use_draft: bool = False,
        created_by: str = "",
    ) -> dict[str, Any]:
        """Create a replay copy job for one sample item; returns the row."""
        with self.job_db.write() as conn:
            item = self._get_item(conn, workspace_id, item_id)
            node_key = str(item["node_key"])
            job = self._get_original_job(conn, workspace_id, str(item["job_id"]))
            definition = definition_from_job_snapshot(job)
            if definition is None:
                raise InvalidOperationError(
                    "the original job has no frozen workflow snapshot to replay from"
                )
            node = definition.nodes.get(node_key)
            if node is None:
                raise InvalidOperationError(
                    f"node {node_key!r} is not part of the job's frozen workflow snapshot"
                )
            if agent_version is not None:
                raise InvalidOperationError(_LEGACY_REPLAY_RETIRED)
        # Identity/revision reads and git resolution must not hold a pool connection.
        profile = ReplayProfileResolver(self.job_db).resolve(
            workspace_id,
            job,
            node,
            revision_id=revision_id,
            use_draft=use_draft,
            node_run_id=item["node_run_id"],
        )
        if profile is None and node.node_type == "agent":
            raise InvalidOperationError(_LEGACY_REPLAY_RETIRED)
        with self.job_db.write() as conn:
            self._reconcile_item_rows(conn, item_id, node_key)
            active = conn.execute(
                "select 1 from quality_replays"
                " where item_id = %s and status in ('pending', 'running') limit 1",
                (item_id,),
            ).fetchone()
            if active is not None:
                raise ConflictError("a replay is already in progress for this sample item")
            replay_id = uuid.uuid4().hex
            conn.execute(
                """
                insert into quality_replays(
                  id, item_id, agent_id, agent_version, created_by
                ) values (%s, %s, %s, %s, %s)
                """,
                (replay_id, item_id, "", None, created_by),
            )
            row = conn.execute(
                f"select {_REPLAY_COLUMNS} from quality_replays where id = %s", (replay_id,)
            ).fetchone()
        replay = dict(row) if row is not None else {"id": replay_id}
        setup = QualityReplaySetup(self.job_db, self.artifact_store, self.object_store)
        try:
            copy_job_id = setup.build_copy_job(
                workspace_id, item, job, definition, node, replay_id, profile
            )
        except Exception as exc:
            # #204 broad-except audit: compensate-then-CLASSIFY (#233
            # variant). The catch is wide because build_copy_job spans the
            # copy job's whole construction (DB writes, artifact copies,
            # snapshot parsing) whose failure space is mixed; but nothing is
            # masked — compensate_failed_setup records business failures as
            # a failed replay row and deletes the row for unexpected ones,
            # JobServiceError re-raises as-is, and everything else converts
            # to InvalidOperationError WITH the original chained (`from`),
            # so programming errors stay visible (traceback + cause) while
            # the half-created replay never blocks retries at the
            # one-active-replay guard.
            # Business failures (expected, user-relevant) are recorded as a
            # failed replay; programming errors are NOT masked as replay
            # business failures — they leave no row behind and propagate.
            setup.compensate_failed_setup(replay_id, exc)
            if isinstance(exc, JobServiceError):
                raise
            raise InvalidOperationError(f"replay setup failed: {exc}") from exc
        with self.job_db.write() as conn:
            conn.execute(
                "update quality_replays set replay_job_id = %s where id = %s",
                (copy_job_id, replay_id),
            )
        notify_schedulable_work()
        replay["replay_job_id"] = copy_job_id
        return ReplayProfileResolver(self.job_db).annotate([replay])[0]

    def replay_profile_options(self, workspace_id: str, item_id: str) -> dict[str, Any]:
        """Revisions / draft an item can replay with (#1079 D6) + the original profile."""
        with self.job_db.write() as conn:
            item = self._get_item(conn, workspace_id, item_id)
            job = self._get_original_job(conn, workspace_id, str(item["job_id"]))
        resolver = ReplayProfileResolver(self.job_db)
        return {"options": resolver.options_for_job(workspace_id, job, str(item["node_key"]))}

    def list_replays(self, workspace_id: str, item_id: str) -> list[dict[str, Any]]:
        with self.job_db.write() as conn:
            item = self._get_item(conn, workspace_id, item_id)
            self._reconcile_item_rows(conn, item_id, str(item["node_key"]))
            rows = conn.execute(
                f"select {_REPLAY_COLUMNS} from quality_replays"
                " where item_id = %s order by created_at desc, id desc",
                (item_id,),
            ).fetchall()
        return ReplayProfileResolver(self.job_db).annotate([dict(row) for row in rows])

    def get_replay_detail(self, workspace_id: str, replay_id: str) -> dict[str, Any]:
        """Replay row (reconciled) plus its labels and copy-job artifacts."""
        with self.job_db.write() as conn:
            row = conn.execute(
                """
                select r.*, i.node_key as item_node_key
                from quality_replays r
                join quality_sample_items i on i.id = r.item_id
                join quality_sample_batches b on b.id = i.batch_id
                where r.id = %s and b.workspace_id = %s
                """,
                (replay_id, workspace_id),
            ).fetchone()
            if row is None:
                raise NotFoundError("Replay not found")
            replay = self._reconcile(conn, dict(row), str(row["item_node_key"]))
            labels = conn.execute(
                """
                select * from quality_labels
                where item_id = %s and target = 'replay' and replay_id = %s
                order by created_at desc, id desc
                """,
                (replay["item_id"], replay_id),
            ).fetchall()
        node_key = str(row["item_node_key"])
        replay.pop("item_node_key", None)
        return {
            "replay": ReplayProfileResolver(self.job_db).annotate([replay])[0],
            "labels": [dict(label) for label in labels],
            "artifacts": artifact_contents(
                self.artifact_store, replay["replay_job_id"], node_key, self.object_store
            ),
            "input_artifacts": self._input_artifacts(replay["replay_job_id"], node_key),
        }

    # -- creation helpers -------------------------------------------------

    def _get_item(
        self, conn: DatabaseConnection, workspace_id: str, item_id: str
    ) -> dict[str, Any]:
        row = conn.execute(
            """
            select i.id, i.batch_id, i.job_id, i.node_key, i.node_run_id, i.agent_version
            from quality_sample_items i
            join quality_sample_batches b on b.id = i.batch_id
            where i.id = %s and b.workspace_id = %s
            """,
            (item_id, workspace_id),
        ).fetchone()
        if row is None:
            raise NotFoundError("Sample item not found")
        return dict(row)

    @staticmethod
    def _get_original_job(
        conn: DatabaseConnection, workspace_id: str, job_id: str
    ) -> dict[str, Any]:
        row = conn.execute(
            "select * from jobs where id = %s and workspace_id = %s",
            (job_id, workspace_id),
        ).fetchone()
        if row is None:
            raise InvalidOperationError(
                "the original job no longer exists; its frozen inputs cannot be replayed"
            )
        return dict(row)

    # -- status reconciliation ---------------------------------------------

    def _reconcile_item_rows(self, conn: DatabaseConnection, item_id: str, node_key: str) -> None:
        rows = conn.execute(
            f"select {_REPLAY_COLUMNS} from quality_replays"
            " where item_id = %s and status not in ('succeeded', 'failed')",
            (item_id,),
        ).fetchall()
        for row in rows:
            self._reconcile(conn, dict(row), node_key)

    def _reconcile(
        self, conn: DatabaseConnection, replay: dict[str, Any], node_key: str
    ) -> dict[str, Any]:
        """Derive the live status from the copy job's target node row."""
        if replay["status"] in _TERMINAL_STATUSES or not replay["replay_job_id"]:
            return replay
        node = conn.execute(
            "select status, error_message from job_nodes where job_id = %s and node_key = %s",
            (replay["replay_job_id"], node_key),
        ).fetchone()
        if node is None:
            derived, error = "failed", "replay copy job was cleaned up before the replay finished"
        else:
            node_status = str(node["status"])
            if node_status == "completed":
                derived, error = "succeeded", ""
            elif node_status == "failed":
                derived, error = "failed", str(node["error_message"] or "")
            elif node_status == "running":
                derived, error = "running", ""
            elif node_status in ("pending", "ready", "stale"):
                derived, error = "pending", ""
            else:
                derived, error = "failed", f"target node became {node_status} in the copy job"
        if derived == replay["status"]:
            return replay
        if derived in _TERMINAL_STATUSES:
            conn.execute(
                "update quality_replays set status = %s, error_message = %s,"
                " finished_at = current_timestamp where id = %s",
                (derived, error, replay["id"]),
            )
        else:
            conn.execute(
                "update quality_replays set status = %s where id = %s",
                (derived, replay["id"]),
            )
        refreshed = conn.execute(
            f"select {_REPLAY_COLUMNS} from quality_replays where id = %s", (replay["id"],)
        ).fetchone()
        return dict(refreshed) if refreshed is not None else replay

    def _input_artifacts(self, replay_job_id: str, node_key: str) -> list[dict[str, Any]]:
        """Frozen upstream inputs shared with the copy job (comparison aid)."""
        if not replay_job_id:
            return []
        upstream: set[str] = set()
        if self.artifact_store is not None:
            upstream = {
                str(ref["node_key"]) for ref in self.artifact_store.refs_for_job(replay_job_id)
            }
        if self.object_store is not None and self.object_store.enabled:
            upstream |= {
                str(row["node_key"]) for row in self.object_store.rows_for_job(replay_job_id)
            }
        upstream -= {node_key}
        if not upstream:
            return []
        return artifact_contents(self.artifact_store, replay_job_id, upstream, self.object_store)
