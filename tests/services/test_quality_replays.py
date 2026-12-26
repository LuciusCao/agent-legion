"""Quality replays: copy-job creation, frozen inputs, version pins (schema v29)."""

from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from server.app.db.transaction import write_transaction
from server.app.services.artifact_store import ArtifactStore
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.job_errors import ConflictError, InvalidOperationError, NotFoundError
from server.app.services.quality_labels import QualityLabelService
from server.app.services.quality_replay_setup import QualityReplaySetup
from server.app.services.quality_replays import QualityReplayService
from server.app.services.workflow_revision_format import definition_hash, serialize_definition
from server.app.storage_paths import resolve_job_dir
from server.app.workflows.schema import WorkflowDefinition, WorkflowIntake, WorkflowNode
from tests.fakes.artifact_rows import seed_artifact_row
from tests.fakes.storage import FakeObjectStorage
from tests.helpers.legacy_agent_definitions import seed_workspace_agent_definitions
from tests.postgres_support import TEST_DATABASE_URL

pytestmark = pytest.mark.fresh_schema

AGENT_ID = "example-write-script-v1"  # demo template, seeded per workspace (v46)
CAPABILITY = "write_script"


def _definition() -> WorkflowDefinition:
    return WorkflowDefinition(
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
                capability=CAPABILITY,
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


class _Env:
    def __init__(
        self,
        job_db,
        tmp_path: Path,
        route_kind: str,
        definition: WorkflowDefinition | None = None,
        target_node: str = "generate",
    ) -> None:
        self.job_db = job_db
        self.tmp_path = tmp_path
        ws = job_db.create_workspace(name="Replay WS")
        self.workspace_id = str(ws["id"])
        definition = definition or _definition()
        if route_kind == "agent" and definition.nodes[target_node].node_type != "agent":
            # Route rows only bind snapshot nodes typed ``agent`` (#935 R1): the
            # legacy Agent-version pin path needs a legacy (not inlined) agent node.
            nodes = dict(definition.nodes)
            nodes[target_node] = replace(nodes[target_node], node_type="agent")
            definition = replace(definition, nodes=nodes)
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
        target_id = AGENT_ID if route_kind == "agent" else "code-default"
        if route_kind == "agent":
            # Agent definitions are workspace-scoped (schema v46): the demo
            # templates seed into this workspace before routes reference them.
            seed_workspace_agent_definitions(self.workspace_id)
        with write_transaction(TEST_DATABASE_URL) as conn:
            conn.execute(
                "insert into workspace_node_routes("
                "workspace_id, node_key, target_kind, target_id)"
                " values (%s, %s, %s, %s)",
                (self.workspace_id, target_node, route_kind, target_id),
            )
            conn.execute(
                "update job_nodes set status='completed', finished_at=current_timestamp"
                " where job_id=%s",
                (self.job_id,),
            )
            run = conn.execute(
                "insert into node_runs(job_id, node_key, status) values (%s, %s, 'completed')"
                " returning id",
                (self.job_id, target_node),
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
                (run["id"], self.job_id, target_node, CAPABILITY),
            )

    def service(
        self,
        artifact_store: ArtifactStore | None = None,
        object_store: JobArtifactObjectStore | None = None,
    ) -> QualityReplayService:
        return QualityReplayService(self.job_db, artifact_store, object_store=object_store)

    def node_statuses(self, job_id: str) -> dict[str, str]:
        return {row["node_key"]: row["status"] for row in self.job_db.list_job_nodes(job_id)}

    def set_copy_node_status(self, job_id: str, status: str, error: str = "") -> None:
        with write_transaction(TEST_DATABASE_URL) as conn:
            conn.execute(
                "update job_nodes set status=%s, error_message=%s,"
                " finished_at=current_timestamp where job_id=%s and node_key='generate'",
                (status, error, job_id),
            )

    def copy_run_pins(self, replay: dict) -> dict:
        copy_job = self.job_db.get_job(str(replay["replay_job_id"]))
        run = self.job_db.get_run(str(copy_job["run_id"]))
        return json.loads(str(run["frozen_pins_json"]))


@pytest.fixture
def env(job_db, tmp_path):
    return _Env(job_db, tmp_path, "handler_executor")


@pytest.fixture
def agent_env(job_db, tmp_path):
    return _Env(job_db, tmp_path, "agent")


def test_create_replay_builds_isolated_copy_job(env) -> None:
    replay = env.service().create_replay(env.workspace_id, "item-1", created_by="user:test")

    assert replay["status"] == "pending"
    assert replay["agent_version"] is None
    copy_job_id = str(replay["replay_job_id"])
    assert copy_job_id != env.job_id
    assert f"replay-{replay['id']}" in copy_job_id

    statuses = env.node_statuses(copy_job_id)
    assert statuses == {"intake": "completed", "generate": "pending", "assemble": "not_applicable"}

    # Frozen input was copied; the original job is untouched.
    copy_job = env.job_db.get_job(copy_job_id)
    copied = resolve_job_dir(copy_job, env.job_db.jobs_dir) / "question.json"
    assert copied.read_text(encoding="utf-8") == '{"q": 1}'
    assert not (resolve_job_dir(copy_job, env.job_db.jobs_dir) / "key_info.json").exists()
    original_dir = resolve_job_dir(env.job, env.job_db.jobs_dir)
    assert (original_dir / "key_info.json").read_text(encoding="utf-8") == '{"key": true}'
    assert env.node_statuses(env.job_id) == {
        "intake": "completed",
        "generate": "completed",
        "assemble": "completed",
    }

    # The copy job shares the original's frozen workflow snapshot.
    assert copy_job["workflow_definition_hash"] == env.job["workflow_definition_hash"]
    assert (
        copy_job["workflow_definition_snapshot_json"]
        == (env.job["workflow_definition_snapshot_json"])
    )


@pytest.mark.parametrize("gzip_form", [False, True])
def test_replay_hydrates_frozen_nested_input_from_authority(
    job_db, tmp_path, gzip_form: bool
) -> None:
    """A released CAS ref plus an evicted job_dir cache still replays exact bytes."""
    name = "frozen/nested/question.json"
    payload = b'{"q": "original"}'
    base = _definition()
    nodes = dict(base.nodes)
    nodes["intake"] = replace(nodes["intake"], outputs=[name])
    nodes["generate"] = replace(nodes["generate"], inputs=[name])
    env = _Env(
        job_db,
        tmp_path,
        "handler_executor",
        definition=replace(base, nodes=nodes),
    )
    storage = FakeObjectStorage()
    object_store = JobArtifactObjectStore(job_db, storage)
    key = f"jobs/{env.workspace_id}/{env.job_id}/.v/frozen/{name}"
    stored = gzip.compress(payload) if gzip_form else payload
    if gzip_form:
        key += ".gz"
    storage.objects[key] = stored
    seed_artifact_row(
        object_store,
        workspace_id=env.workspace_id,
        job_id=env.job_id,
        node_key="intake",
        name=name,
        storage_key=key,
        size_bytes=len(stored),
        content_hash=hashlib.sha256(payload).hexdigest(),
    )
    original_dir = resolve_job_dir(env.job, job_db.jobs_dir)
    assert not (original_dir / name).exists()

    replay = env.service(object_store=object_store).create_replay(env.workspace_id, "item-1")

    assert replay["status"] == "pending"
    copy_job = job_db.get_job(str(replay["replay_job_id"]))
    assert (resolve_job_dir(copy_job, job_db.jobs_dir) / name).read_bytes() == payload
    assert not (original_dir / name).exists()
    assert storage.opened > 0


def test_replay_hydrates_active_source_only_into_isolated_target(job_db, tmp_path) -> None:
    """A running source and its active downstream lease never see hydration writes."""
    env = _Env(job_db, tmp_path, "handler_executor")
    payload = b'{"q": 1}'
    original_dir = resolve_job_dir(env.job, job_db.jobs_dir)
    (original_dir / "question.json").unlink()
    storage = FakeObjectStorage()
    object_store = JobArtifactObjectStore(job_db, storage)
    key = f"jobs/{env.workspace_id}/{env.job_id}/.v/frozen/question.json"
    storage.objects[key] = payload
    seed_artifact_row(
        object_store,
        workspace_id=env.workspace_id,
        job_id=env.job_id,
        node_key="intake",
        name="question.json",
        storage_key=key,
        size_bytes=len(payload),
        content_hash=hashlib.sha256(payload).hexdigest(),
    )
    with job_db.write() as conn:
        conn.execute("update jobs set status='running' where id=%s", (env.job_id,))
        run = conn.execute(
            "insert into node_runs(job_id, node_key, status) values (%s, 'assemble', 'running')"
            " returning id",
            (env.job_id,),
        ).fetchone()
        conn.execute(
            "insert into executor_leases("
            " id, execution_id, executor_id, workspace_id, job_id, node_key, node_run_id,"
            " status, acquired_at, heartbeat_at, expires_at)"
            " values ('active-source-lease', 'active-source-exec', 'code', %s, %s,"
            " 'assemble', %s, 'active', now(), now(), now() + make_interval(hours => 1))",
            (env.workspace_id, env.job_id, run["id"]),
        )

    replay = env.service(object_store=object_store).create_replay(env.workspace_id, "item-1")

    assert replay["status"] == "pending"
    assert not (original_dir / "question.json").exists()
    copy_job = job_db.get_job(str(replay["replay_job_id"]))
    copied = resolve_job_dir(copy_job, job_db.jobs_dir) / "question.json"
    assert copied.read_bytes() == payload
    assert hashlib.sha256(copied.read_bytes()).hexdigest() == hashlib.sha256(payload).hexdigest()
    with job_db.read() as conn:
        source = conn.execute("select status from jobs where id=%s", (env.job_id,)).fetchone()
        lease = conn.execute(
            "select status from executor_leases where id='active-source-lease'"
        ).fetchone()
    assert source["status"] == "running"
    assert lease["status"] == "active"


def test_create_replay_skips_implicit_consumers(job_db, tmp_path) -> None:
    """#759：隐式下游（无显式边的 input 消费者）在 replay 副本中必须跳过。

    目标节点产物落地后调度器靠输入文件出现解锁，不跳过的隐式消费者会在
    副本里被调度执行，违背「副本永不调度到被回放节点之后」的语义。突变
    自检锚点：consumer 不在 gen 的显式下游里，not_applicable 只能靠隐式
    消费边变绿。
    """
    definition = WorkflowDefinition(
        key="test",
        label="Test",
        intake=WorkflowIntake(),
        nodes={
            "gen": WorkflowNode(key="gen", label="gen", capability=CAPABILITY, outputs=["k.json"]),
            "consumer": WorkflowNode(
                key="consumer",
                label="consumer",
                capability="assemble",
                inputs=["k.json"],
                outputs=["c.json"],
            ),
        },
    )
    env = _Env(job_db, tmp_path, "handler_executor", definition=definition, target_node="gen")

    replay = env.service().create_replay(env.workspace_id, "item-1", created_by="user:test")

    assert replay["status"] == "pending"
    statuses = env.node_statuses(str(replay["replay_job_id"]))
    assert statuses == {"gen": "pending", "consumer": "not_applicable"}


def test_create_replay_skips_implicit_producer(job_db, tmp_path) -> None:
    """#759：回放隐式消费者时，其无显式边的生产者同样不得留在 pending。

    skipped 按「全部可执行节点 − 祖先 − 目标」集差构造：任何未建模的依赖
    渠道（含平行分支）都不会让副本出现永不收敛的 pending 节点。
    """
    definition = WorkflowDefinition(
        key="test",
        label="Test",
        intake=WorkflowIntake(),
        nodes={
            "producer": WorkflowNode(
                key="producer", label="producer", capability="assemble", outputs=["k.json"]
            ),
            "gen": WorkflowNode(
                key="gen",
                label="gen",
                capability=CAPABILITY,
                inputs=["k.json"],
                outputs=["c.json"],
            ),
        },
    )
    env = _Env(job_db, tmp_path, "handler_executor", definition=definition, target_node="gen")
    (resolve_job_dir(env.job, job_db.jobs_dir) / "k.json").write_text("{}", encoding="utf-8")

    replay = env.service().create_replay(env.workspace_id, "item-1", created_by="user:test")

    assert replay["status"] == "pending"
    statuses = env.node_statuses(str(replay["replay_job_id"]))
    assert statuses == {"producer": "not_applicable", "gen": "pending"}


def test_replay_status_reconciles_from_copy_job(env) -> None:
    service = env.service()
    replay = service.create_replay(env.workspace_id, "item-1")
    copy_job_id = str(replay["replay_job_id"])

    env.set_copy_node_status(copy_job_id, "running")
    (listed,) = service.list_replays(env.workspace_id, "item-1")
    assert listed["status"] == "running"

    env.set_copy_node_status(copy_job_id, "failed", "boom")
    detail = service.get_replay_detail(env.workspace_id, str(replay["id"]))
    assert detail["replay"]["status"] == "failed"
    assert detail["replay"]["error_message"] == "boom"
    assert detail["replay"]["finished_at"] is not None

    # Terminal rows stop reconciling even if the copy job is later cleaned up.
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute("delete from jobs where id=%s", (copy_job_id,))
    detail = service.get_replay_detail(env.workspace_id, str(replay["id"]))
    assert detail["replay"]["status"] == "failed"


def test_replay_success_converges_copy_job(env) -> None:
    service = env.service()
    replay = service.create_replay(env.workspace_id, "item-1")
    copy_job_id = str(replay["replay_job_id"])
    env.set_copy_node_status(copy_job_id, "completed")
    detail = service.get_replay_detail(env.workspace_id, str(replay["id"]))
    assert detail["replay"]["status"] == "succeeded"
    assert detail["replay"]["finished_at"] is not None


def test_second_active_replay_rejected(env) -> None:
    service = env.service()
    service.create_replay(env.workspace_id, "item-1")
    with pytest.raises(ConflictError):
        service.create_replay(env.workspace_id, "item-1")

    # Once the first replay reaches a terminal state a new one is allowed.
    replay = service.list_replays(env.workspace_id, "item-1")[0]
    env.set_copy_node_status(str(replay["replay_job_id"]), "completed")
    again = service.create_replay(env.workspace_id, "item-1")
    assert again["id"] != replay["id"]
    assert len(service.list_replays(env.workspace_id, "item-1")) == 2


def test_missing_frozen_input_rejected(env) -> None:
    resolve_job_dir(env.job, env.job_db.jobs_dir).joinpath("question.json").unlink()
    with pytest.raises(InvalidOperationError, match="frozen inputs"):
        env.service().create_replay(env.workspace_id, "item-1")
    # The failed attempt is recorded and does not block a later retry.
    (replay,) = env.service().list_replays(env.workspace_id, "item-1")
    assert replay["status"] == "failed"
    assert "frozen inputs" in replay["error_message"]


def test_missing_original_job_rejected(env) -> None:
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute("delete from jobs where id=%s", (env.job_id,))
    with pytest.raises(InvalidOperationError, match="original job no longer exists"):
        env.service().create_replay(env.workspace_id, "item-1")


def test_missing_snapshot_rejected(env) -> None:
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute(
            "update jobs set workflow_definition_snapshot_json='' where id=%s", (env.job_id,)
        )
    with pytest.raises(InvalidOperationError, match="frozen workflow snapshot"):
        env.service().create_replay(env.workspace_id, "item-1")


def test_unknown_item_and_cross_workspace_rejected(env) -> None:
    with pytest.raises(NotFoundError):
        env.service().create_replay(env.workspace_id, "missing")
    with pytest.raises(NotFoundError):
        env.service().create_replay("ws-other", "item-1")


def _write_counts(job_db) -> dict[str, int]:
    tables = ("quality_replays", "runs", "jobs", "agent_execution_requests")
    with job_db.connect() as conn:
        return {
            table: int(conn.execute(f"select count(*) as n from {table}").fetchone()["n"])
            for table in tables
        }


def _record_sample_version(version: int) -> None:
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute(
            "update quality_sample_items set agent_version=%s where id='item-1'", (version,)
        )


@pytest.mark.parametrize("agent_version", [None, 1, 99])
def test_legacy_agent_version_replay_creation_is_retired(agent_env, agent_version) -> None:
    """#936: neither an explicit nor a sampled legacy pin may create a replay."""
    _record_sample_version(1)
    before = _write_counts(agent_env.job_db)

    with pytest.raises(InvalidOperationError, match="retired.*revision_id"):
        agent_env.service().create_replay(
            agent_env.workspace_id, "item-1", agent_version=agent_version
        )

    assert _write_counts(agent_env.job_db) == before


def test_agent_version_field_is_retired_for_code_nodes(env) -> None:
    before = _write_counts(env.job_db)
    with pytest.raises(InvalidOperationError, match="retired.*revision_id"):
        env.service().create_replay(env.workspace_id, "item-1", agent_version=1)
    assert _write_counts(env.job_db) == before


def test_historical_replay_identity_remains_readable(agent_env) -> None:
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute(
            "insert into quality_replays("
            "id, item_id, agent_id, agent_version, status, created_by, finished_at)"
            " values ('legacy-replay', 'item-1', %s, 7, 'succeeded', 'user:legacy',"
            " current_timestamp)",
            (AGENT_ID,),
        )
    service = agent_env.service()

    (listed,) = service.list_replays(agent_env.workspace_id, "item-1")
    detail = service.get_replay_detail(agent_env.workspace_id, "legacy-replay")

    for replay in (listed, detail["replay"]):
        assert replay["id"] == "legacy-replay"
        assert replay["agent_id"] == AGENT_ID
        assert replay["agent_version"] == 7
        assert replay["status"] == "succeeded"


def test_upstream_artifact_refs_shared_with_copy(env, tmp_path) -> None:
    store = ArtifactStore(tmp_path / "artifacts", TEST_DATABASE_URL)
    digest = store.put(b'{"q": 1}')
    store.add_ref(env.job_id, "intake", "question.json", digest)
    store.add_ref(env.job_id, "generate", "key_info.json", store.put(b'{"key": true}'))

    service = env.service(store)
    replay = service.create_replay(env.workspace_id, "item-1")
    refs = {
        (ref["node_key"], ref["name"]): ref["hash"]
        for ref in store.refs_for_job(str(replay["replay_job_id"]))
    }
    # Upstream refs are shared (same content hash); the target node's own
    # outputs are not pre-seeded.
    assert refs == {("intake", "question.json"): digest}

    detail = service.get_replay_detail(env.workspace_id, str(replay["id"]))
    assert [a["name"] for a in detail["input_artifacts"]] == ["question.json"]
    assert detail["input_artifacts"][0]["content"] == '{"q": 1}'
    assert detail["artifacts"] == []


def test_replay_labels(env) -> None:
    service = env.service()
    replay = service.create_replay(env.workspace_id, "item-1")
    labels = QualityLabelService(TEST_DATABASE_URL)

    with pytest.raises(InvalidOperationError, match="require a replay_id"):
        labels.add_label(env.workspace_id, "item-1", verdict="good", target="replay")
    with pytest.raises(NotFoundError, match="Replay not found"):
        labels.add_label(
            env.workspace_id, "item-1", verdict="good", target="replay", replay_id="missing"
        )

    label = labels.add_label(
        env.workspace_id,
        "item-1",
        verdict="bad",
        reason_codes=["fact_error"],
        target="replay",
        replay_id=str(replay["id"]),
    )
    assert label["target"] == "replay"
    assert label["replay_id"] == replay["id"]

    detail = service.get_replay_detail(env.workspace_id, str(replay["id"]))
    assert [row["verdict"] for row in detail["labels"]] == ["bad"]


def test_copy_job_creation_failure_compensates_run(env, monkeypatch) -> None:
    """create_run commits before create_jobs_bulk; a bulk failure must not
    leave the replay run orphaned in 'created' with no jobs."""

    def fail_bulk(**kwargs):
        raise RuntimeError("bulk insert boom")

    monkeypatch.setattr(env.job_db, "create_jobs_bulk", fail_bulk)

    # A programming error is not a replay business failure (#204): the
    # half-created replay row is compensated away and the error surfaces
    # as a 400-wrapped setup failure instead of a recorded failed replay.
    with pytest.raises(InvalidOperationError, match="replay setup failed"):
        env.service().create_replay(env.workspace_id, "item-1")

    assert env.job_db.list_runs(env.workspace_id) == []
    # No replay row is left behind and a later retry is not blocked.
    assert env.service().list_replays(env.workspace_id, "item-1") == []
    monkeypatch.undo()
    retry = env.service().create_replay(env.workspace_id, "item-1")
    assert retry["status"] == "pending"


def test_programming_error_is_not_recorded_as_replay_failure(env, monkeypatch) -> None:
    """#204: an unexpected error in copy-job setup must not masquerade as a
    replay business failure — no replay row is recorded, the traceback is
    logged, and a retry after the bug is fixed is not blocked."""

    service = env.service()
    real_build = QualityReplaySetup.build_copy_job

    def broken_build(*args, **kwargs):
        raise TypeError("cannot unpack non-iterable None (injected bug)")

    monkeypatch.setattr(QualityReplaySetup, "build_copy_job", broken_build)

    with pytest.raises(InvalidOperationError, match="replay setup failed"):
        service.create_replay(env.workspace_id, "item-1")

    assert service.list_replays(env.workspace_id, "item-1") == []
    assert env.job_db.list_runs(env.workspace_id) == []

    # Once the bug is fixed the same item replays without residue.
    monkeypatch.setattr(QualityReplaySetup, "build_copy_job", real_build)
    replay = service.create_replay(env.workspace_id, "item-1")
    assert replay["status"] == "pending"


def test_programming_error_in_copy_setup_keeps_runtime_error_visible(
    env, monkeypatch, caplog
) -> None:
    """A programming error reaching the route layer must stay distinguishable
    from a 4xx business failure: the original exception is chained on the
    wrapped InvalidOperationError and logged with its traceback."""

    def fail_bulk(**kwargs):
        raise TypeError("injected bug: 'NoneType' object is not iterable")

    monkeypatch.setattr(env.job_db, "create_jobs_bulk", fail_bulk)

    with (
        caplog.at_level("ERROR", logger="server.app.services.quality_replay_setup"),
        pytest.raises(InvalidOperationError, match="replay setup failed") as caught,
    ):
        env.service().create_replay(env.workspace_id, "item-1")

    assert isinstance(caught.value.__cause__, TypeError)
    assert any("setup crashed" in record.message for record in caplog.records)
    assert any(record.exc_info for record in caplog.records)


def test_business_failure_still_records_failed_replay(env) -> None:
    """#204 counterpart: business failures keep the legacy behavior — the
    attempt is recorded as a failed replay row and retriable."""

    resolve_job_dir(env.job, env.job_db.jobs_dir).joinpath("question.json").unlink()
    with pytest.raises(InvalidOperationError, match="frozen inputs"):
        env.service().create_replay(env.workspace_id, "item-1")

    (replay,) = env.service().list_replays(env.workspace_id, "item-1")
    assert replay["status"] == "failed"
    assert "frozen inputs" in replay["error_message"]
    assert replay["finished_at"] is not None
