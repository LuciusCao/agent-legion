"""Copy-job construction and failure compensation for quality replays (#204).

Split from ``services/quality_replays.py`` for the file-size budget: this
module owns the setup half of a replay — building the isolated copy job on
frozen inputs, and compensating the half-created state when setup fails.
The exception layering lives here too: business failures (``JobServiceError``
family) are recorded as a failed replay row, programming errors are logged
with their traceback and leave no replay row behind (BOUNDARY-DATA-001: the
``quality_replays`` DELETE goes through the JobQueries facade
``delete_replay_if_active``, not hand-written service SQL).
"""

from __future__ import annotations

import logging
import shutil
from typing import TYPE_CHECKING, Any

from server.app.jobs.job_state_mutations import prepare_replay_copy
from server.app.services.artifact_store import ArtifactStore
from server.app.services.job_errors import InvalidOperationError, JobServiceError
from server.app.services.material_cache import input_document
from server.app.services.node_config_batch import frozen_node_config, run_frozen_payload
from server.app.services.node_profile_pins import PIN_KEY as NODE_PROFILES_PIN_KEY
from server.app.services.quality_replay_profiles import ReplayProfile
from server.app.services.skill_commit_pins import PIN_KEY as SKILL_COMMITS_PIN_KEY
from server.app.storage_paths import resolve_job_dir
from server.app.workflows.capacity_metadata import node_capacity_requirements
from server.app.workflows.definition import WorkflowDefinition, WorkflowNode
from server.app.workflows.execution_control import ancestor_closure

if TYPE_CHECKING:
    from server.app.jobs import JobQueries

logger = logging.getLogger(__name__)


class QualityReplaySetup:
    """Builds and compensates a replay's copy job (no routing/validation)."""

    def __init__(
        self,
        job_db: JobQueries,
        artifact_store: ArtifactStore | None,
    ) -> None:
        self.job_db = job_db
        self.artifact_store = artifact_store

    def build_copy_job(
        self,
        workspace_id: str,
        item: dict[str, Any],
        job: dict[str, Any],
        definition: WorkflowDefinition,
        node: WorkflowNode,
        replay_id: str,
        profile: ReplayProfile | None = None,
    ) -> str:
        """Create the isolated copy job and set its node states atomically."""
        workflow_key = str(job["workspace_id"])
        revision = {
            "id": str(job["workflow_revision_id"] or ""),
            "version": int(job["workflow_version"] or 0),
            "definition_hash": str(job["workflow_definition_hash"] or ""),
            "definition_json": str(job["workflow_definition_snapshot_json"] or ""),
        }
        if profile is not None and profile.snapshot_json is not None:
            # #1079（D6）：所选 revision / 草稿的执行档案已移植进副本快照；
            # 新快照配新哈希，worker 按哈希缓存的已解析定义不会与原 job 混用。
            revision["definition_json"] = profile.snapshot_json
            revision["definition_hash"] = profile.snapshot_hash
        # Frozen intake state keeps the replay faithful to the original run.
        original_payload = run_frozen_payload(self.job_db, job)
        frozen = frozen_node_config(original_payload, node.key)
        quality_replay = {
            "replay_id": replay_id,
            "item_id": str(item["id"]),
            "source_job_id": str(job["id"]),
        }
        node_code_versions = (original_payload or {}).get("node_code_versions") or {}
        # #936: new replays never write a legacy pin. The empty member keeps
        # the established run-id digest and reconstructed-payload shape.
        agent_versions: dict[str, Any] = {}
        node_profiles = {node.key: profile.pin} if profile is not None else {}
        skill_commits = (
            {node.key: profile.skill_pin}
            if profile is not None and profile.skill_pin is not None
            else {}
        )
        # The digest payload mirrors the retired batch payload so the
        # deterministic run id is stable across the cutover; the authoritative
        # pins land on the run row and the frozen config on the copy job
        # (RUN-FREEZE-001).
        digest_payload = {
            "quality_replay": quality_replay,
            "node_config": {node.key: frozen} if frozen is not None else {},
            "node_code_versions": node_code_versions,
            "agent_versions": agent_versions,
        }
        if node_profiles:
            # Only when present: pre-#1079 replays keep their digest (run id).
            digest_payload[NODE_PROFILES_PIN_KEY] = node_profiles
        batch = self.job_db.create_run(
            workflow_key,
            "quality_replay",
            digest_payload,
            workspace_id,
            frozen_pins={
                "quality_replay": quality_replay,
                "node_code_versions": node_code_versions,
                "agent_versions": agent_versions,
                NODE_PROFILES_PIN_KEY: node_profiles,
                # #322: commit pins are replay authority only, never digest input.
                **({SKILL_COMMITS_PIN_KEY: skill_commits} if skill_commits else {}),
            },
        )
        original_input = input_document(job)
        candidate = {
            "entity_id": f"replay-{replay_id}",
            "entity_type": str(job["source_type"] or "question"),
            "title": f"Quality replay of {job['title'] or job['id']}",
            "stem": str(job["stem"] or ""),
            **({"input": original_input} if original_input else {}),
        }
        try:
            # create_jobs_bulk returns job ids (#467 A3); the copy job's row
            # is read back through the facade for the id only.
            owned_ids = self.job_db.create_jobs_bulk(
                candidates=[candidate],
                workflow_key=workflow_key,
                run_id=str(batch["id"]),
                node_keys=list(definition.executable_nodes),
                workspace_id=workspace_id,
                revision=revision,
                needs_capacity_by_node=node_capacity_requirements(definition),
                frozen_config={node.key: frozen} if frozen is not None else {},
            )
            # #735: an empty ownership result is unreachable for a replay —
            # the copy job id derives from the replay id, and the
            # deterministic run id from a payload frozen on the ORIGINAL job,
            # so a retry rebuild takes the same-run update arm. Guard anyway:
            # a bare [0] IndexError would masquerade as a programming crash
            # instead of naming the ownership loss.
            if not owned_ids:
                raise RuntimeError(
                    f"quality replay copy job lost to another run (replay {replay_id})"
                )
            copy_job_id = str(owned_ids[0])
        except Exception:
            # #204 broad-except audit: both business rejections (ValueError → 400 in the run
            # service) and programming errors land here; either way the
            # orphaned run row must go. The bare re-raise keeps the original
            # error type for the classification in create_replay above.
            # create_run committed before create_jobs_bulk ran; compensate the
            # orphaned run row like the items/sync-intake paths do.
            self.discard_empty_run(str(batch["id"]))
            raise
        try:
            copy_job = self.job_db.get_job(copy_job_id)
            if copy_job is None:  # pragma: no cover - committed chunk cannot vanish
                raise RuntimeError(f"quality replay copy job {copy_job_id} vanished after commit")
            self._copy_frozen_inputs(job, copy_job, node)
            self._copy_artifact_refs(str(job["id"]), copy_job_id, definition, node.key)
            # The start node never enters job_nodes (EXEC-WORKFLOW-START-001), so it
            # must not reach prepare_replay_copy's completed_nodes either.
            ancestors = sorted(
                (ancestor_closure(definition, node.key) - {node.key})
                & definition.executable_nodes.keys()
            )
            # #759：skipped 取「全部可执行节点 − 已标记完成的祖先 − 目标」，
            # 不按任何下游枚举——隐式消费边（无显式边的 inputs/outputs
            # 挂接）下的消费者若留在 pending，会在目标产物落地后被输入解锁
            # 调度，违背副本「永不调度到被回放节点之后并随之收敛」的语义；
            # 集差构造对未建模的依赖渠道天然免疫。
            skipped = sorted(set(definition.executable_nodes) - set(ancestors) - {node.key})
            with self.job_db.write() as conn:
                prepare_replay_copy(
                    conn, copy_job_id, completed_nodes=ancestors, skipped_nodes=skipped
                )
        except Exception:
            # #204 broad-except audit: mixed outcome space (InvalidOperationError from missing
            # frozen inputs, ValueError/JobServiceError from the shared
            # helpers, programming errors) — compensation must run for all of
            # them, so the catch stays broad; classification happens in
            # create_replay. The bare re-raise never converts one failure
            # kind into another.
            # Best-effort: the not-exists guard keeps the run once the copy
            # job exists, so this only cleans up if job creation rolled back.
            self.discard_empty_run(str(batch["id"]))
            # Never leave a fully-pending copy job behind: the scheduler would
            # run the whole workflow. Fail it so it drops out of the scan.
            with self.job_db.write() as conn:
                conn.execute(
                    "update jobs set status='failed',"
                    " error_message='quality replay setup failed',"
                    " updated_at=current_timestamp"
                    " where id = %s and status not in ('completed', 'failed')",
                    (copy_job_id,),
                )
            raise
        return copy_job_id

    def compensate_failed_setup(self, replay_id: str, exc: Exception) -> None:
        """Undo the replay row after ``build_copy_job`` failed (#204).

        Business failures are a normal outcome (the failed attempt is recorded
        as a replay row), so they mark the replay failed. Unexpected errors
        must not masquerade as replay business failures: the half-created
        replay row is removed (it would otherwise block retries at the
        one-active-replay guard) and the error is logged with its traceback
        for operators while the exception keeps propagating.
        """
        if isinstance(exc, JobServiceError):
            self._fail_replay(replay_id, f"replay setup failed: {exc}")
            return
        logger.error("Replay %s setup crashed", replay_id, exc_info=exc)
        self.job_db.delete_replay_if_active(replay_id)

    def discard_empty_run(self, run_id: str) -> None:
        # #204 broad-except audit: best-effort cleanup of the run row after
        # copy-job creation failed; never mask the original failure. This is the
        # deliberate safety net here: cleanup must not replace the original
        # error, whatever it was, and the fallback warning (run id, failure
        # of the cleanup itself) is the actionable signal — the original
        # exception keeps propagating to the caller either way.
        try:
            self.job_db.delete_run_without_jobs(run_id)
        except Exception:
            logger.warning("run %s left orphaned after replay setup failed", run_id)

    def _copy_frozen_inputs(
        self, job: dict[str, Any], copy_job: dict[str, Any], node: WorkflowNode
    ) -> None:
        source_dir = resolve_job_dir(job, self.job_db.jobs_dir)
        target_dir = resolve_job_dir(copy_job, self.job_db.jobs_dir)
        missing = [name for name in node.inputs if not (source_dir / name).is_file()]
        if missing:
            raise InvalidOperationError(
                "frozen inputs are missing from the original job directory: "
                + ", ".join(sorted(missing))
            )
        for name in node.inputs:
            shutil.copy2(source_dir / name, target_dir / name)

    def _copy_artifact_refs(
        self, job_id: str, copy_job_id: str, definition: WorkflowDefinition, node_key: str
    ) -> None:
        """Share upstream artifact refs (same content hash) with the copy job."""
        if self.artifact_store is None:
            return
        ancestors = ancestor_closure(definition, node_key) - {node_key}
        for ref in self.artifact_store.refs_for_job(job_id):
            if ref["node_key"] in ancestors:
                self.artifact_store.add_ref(copy_job_id, ref["node_key"], ref["name"], ref["hash"])

    def _fail_replay(self, replay_id: str, message: str) -> None:
        with self.job_db.write() as conn:
            conn.execute(
                "update quality_replays set status = 'failed', error_message = %s,"
                " finished_at = current_timestamp where id = %s",
                (message, replay_id),
            )
