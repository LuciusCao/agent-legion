"""Context-compaction config survives quality replay without changing legacy argv."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from server.app.services.quality_replays import QualityReplayService
from server.app.services.workflow_revision_format import definition_hash, serialize_definition
from server.app.storage_paths import resolve_job_dir
from server.app.workflows.schema import WorkflowDefinition, WorkflowIntake, WorkflowNode
from server.app.workflows.velites_command import build_velites_command

pytestmark = pytest.mark.fresh_schema

COMPACTION_FLAGS = (
    "--context-compaction-mode",
    "--context-compaction-trigger-tokens",
    "--context-compaction-keep-turns",
    "--context-compaction-failure-policy",
)


class _Env:
    def __init__(self, job_db, tmp_path: Path) -> None:
        self.job_db = job_db
        workspace = job_db.create_workspace(name="Compaction replay WS")
        self.workspace_id = str(workspace["id"])
        definition = WorkflowDefinition(
            key="test",
            label="Test",
            intake=WorkflowIntake(),
            nodes={
                "intake": WorkflowNode(
                    key="intake",
                    label="intake",
                    capability="intake_items",
                    outputs=["question.json"],
                ),
                "generate": WorkflowNode(
                    key="generate",
                    label="generate",
                    capability="write_script",
                    after=["intake"],
                    inputs=["question.json"],
                    outputs=["key_info.json"],
                ),
                "assemble": WorkflowNode(
                    key="assemble",
                    label="assemble",
                    capability="assemble",
                    after=["generate"],
                    inputs=["key_info.json"],
                    outputs=["final.json"],
                ),
            },
        )
        snapshot = serialize_definition(definition)
        self.job = job_db.create_job(
            workflow_key="test",
            source_type="question",
            source_id="Q1",
            run_id="",
            title="Q1",
            node_keys=list(definition.nodes),
            workspace_id=self.workspace_id,
            workflow_revision_id="rev-1",
            workflow_version=3,
            workflow_definition_hash=definition_hash(snapshot),
            workflow_definition_snapshot_json=snapshot,
        )
        self.job_id = str(self.job["id"])
        job_dir = resolve_job_dir(self.job, job_db.jobs_dir)
        (job_dir / "question.json").write_text('{"q": 1}', encoding="utf-8")
        (job_dir / "key_info.json").write_text('{"key": true}', encoding="utf-8")
        with job_db.write() as conn:
            conn.execute(
                "insert into workspace_node_routes("
                "workspace_id, node_key, target_kind, target_id)"
                " values (%s, %s, %s, %s)",
                (self.workspace_id, "generate", "handler_executor", "code-default"),
            )
            conn.execute(
                "update job_nodes set status='completed', finished_at=current_timestamp"
                " where job_id=%s",
                (self.job_id,),
            )
            run = conn.execute(
                "insert into node_runs(job_id, node_key, status) values (%s, %s, 'completed')"
                " returning id",
                (self.job_id, "generate"),
            ).fetchone()
            conn.execute(
                "insert into quality_sample_batches(id, workspace_id, name, sample_size)"
                " values ('batch-1', %s, 'batch', 10)",
                (self.workspace_id,),
            )
            conn.execute(
                "insert into quality_sample_items("
                "id, batch_id, node_run_id, job_id, node_key, capability)"
                " values ('item-1', 'batch-1', %s, %s, %s, %s)",
                (run["id"], self.job_id, "generate", "write_script"),
            )

    def service(self) -> QualityReplayService:
        return QualityReplayService(self.job_db, None)


@pytest.fixture
def env(job_db, tmp_path: Path) -> _Env:
    return _Env(job_db, tmp_path)


def _freeze_original(env: _Env, config: dict | None) -> None:
    node_config = {"generate": config} if config is not None else {}
    run = env.job_db.create_run("test", "question", {"node_config": node_config}, env.workspace_id)
    with env.job_db.write() as conn:
        conn.execute(
            "update jobs set run_id=%s, frozen_config_json=%s where id=%s",
            (
                str(run["id"]),
                json.dumps(node_config) if config is not None else None,
                env.job_id,
            ),
        )


def _copied_config(env: _Env, replay: dict) -> dict:
    copy_job = env.job_db.get_job(str(replay["replay_job_id"]))
    raw = copy_job["frozen_config_json"]
    frozen = json.loads(str(raw)) if raw else {}
    return frozen.get("generate") or {}


def _argv(config: dict) -> list[str]:
    return build_velites_command(
        {"tools": [], "config": config, "execution": {"binary": "velites"}},
        skill_dir=Path("/skill"),
        session_dir=Path("/session"),
        session_name="replay:generate",
        prompt_file=Path("/prompt.md"),
        prompt_instruction="Execute the attached node instructions.",
    )


def test_legacy_replay_keeps_compaction_off_without_new_flags(env: _Env) -> None:
    _freeze_original(env, None)

    replay = env.service().create_replay(env.workspace_id, "item-1", created_by="user:test")

    assert _copied_config(env, replay) == {}
    cmd = _argv(_copied_config(env, replay))
    assert all(flag not in cmd for flag in COMPACTION_FLAGS)


def test_replay_maps_each_frozen_compaction_config_key(env: _Env) -> None:
    frozen = {
        "context_compaction_mode": "summary",
        "context_compaction_trigger_tokens": 120000,
        "context_compaction_keep_turns": 2,
        "context_compaction_failure_policy": "fail",
    }
    _freeze_original(env, frozen)

    replay = env.service().create_replay(env.workspace_id, "item-1", created_by="user:test")

    copied = _copied_config(env, replay)
    assert copied == frozen
    cmd = _argv(copied)
    start = cmd.index("--context-compaction-mode")
    assert cmd[start : start + 8] == [
        "--context-compaction-mode",
        "summary",
        "--context-compaction-trigger-tokens",
        "120000",
        "--context-compaction-keep-turns",
        "2",
        "--context-compaction-failure-policy",
        "fail",
    ]
