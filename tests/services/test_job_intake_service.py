import pytest

from server.app.jobs.job_id_encoding import encode_job_id
from server.app.jobs.storage_layout import job_storage_dir
from server.app.services import job_intake_chunks
from server.app.services.demo_node_seed import seed_demo_workspace_node_codes
from server.app.services.job_errors import InvalidOperationError, NotFoundError
from server.app.services.job_intake import JobIntakeService
from server.app.services.workflow_revisions import WorkflowRevisionService
from tests.helpers import load_demo_legacy_intake_definition


def _create_workspace_with_revision(
    job_db, settings, workflow_key="education_video_problems_generation"
):
    workspace = job_db.create_workspace("default")
    # The demo workflow no longer declares intake modes (#154); these tests
    # exercise the job-batches intake service, so seed the legacy variant.
    definition = load_demo_legacy_intake_definition()
    seed_demo_workspace_node_codes(settings, workspace["id"])
    WorkflowRevisionService(job_db).ensure_active_revision(workspace["id"], definition)
    return workspace


@pytest.fixture
def intake_service(job_db, settings):
    _create_workspace_with_revision(job_db, settings)
    return JobIntakeService(job_db, settings)


def test_job_intake_creates_direct_id_jobs(job_db, settings):
    _create_workspace_with_revision(job_db, settings)
    service = JobIntakeService(job_db, settings)

    result = service.create_batch(
        "default",
        {
            "workflow_key": "education_video_problems_generation",
            "source_kind": "direct_ids",
            "entity": "question",
            "knowledge_point_ids": ["Q1", "Q1", " Q2 "],
        },
    )

    assert result["created_count"] == 2
    assert [job["source_id"] for job in result["jobs"]] == ["Q1", "Q2"]
    assert [job["storage_dir"] for job in result["jobs"]] == [
        str(
            job_storage_dir(
                settings.jobs_dir,
                "default",
                encode_job_id("default", "education_video_problems_generation", "Q1"),
            )
        ),
        str(
            job_storage_dir(
                settings.jobs_dir,
                "default",
                encode_job_id("default", "education_video_problems_generation", "Q2"),
            )
        ),
    ]
    for job in result["jobs"]:
        assert job_storage_dir(settings.jobs_dir, "default", job["id"]).is_dir()


def test_job_intake_rejects_items_over_per_run_limit(job_db, settings):
    """The per-run cap covers the intake path too (P1 on #374): an unbounded
    question_ids list would hit the same memory / transaction-length wall
    the /runs cap exists for, before the first job executes."""
    _create_workspace_with_revision(job_db, settings)
    settings.executor_runtime.workflows.max_items_per_run = 2
    service = JobIntakeService(job_db, settings)

    with pytest.raises(InvalidOperationError, match="exceed the per-run limit: 3 > 2"):
        service.create_batch(
            "default",
            {
                "workflow_key": "education_video_problems_generation",
                "source_kind": "direct_ids",
                "entity": "question",
                "knowledge_point_ids": ["Q1", "Q2", "Q3"],
            },
        )


def test_job_intake_rejects_missing_workspace(intake_service):
    with pytest.raises(NotFoundError, match="Workspace not found"):
        intake_service.create_batch(
            "missing",
            {
                "workflow_key": "education_video_problems_generation",
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": ["Q1"],
                "knowledge_codes": [],
            },
        )


@pytest.mark.parametrize("entity", ["omitted", None, "", " \t"])
def test_job_intake_defensively_requires_explicit_entity_without_side_effects(
    intake_service, job_db, entity
):
    payload = {
        "workflow_key": "education_video_problems_generation",
        "source_kind": "direct_ids",
        "knowledge_point_ids": ["Q1"],
    }
    if entity != "omitted":
        payload["entity"] = entity

    with pytest.raises(InvalidOperationError, match="entity is required"):
        intake_service.create_batch("default", payload)

    assert job_db.list_runs("default") == []
    assert job_db.list_jobs(workspace_id="default") == []


def test_job_intake_rejects_unsupported_entity_mode(intake_service):
    with pytest.raises(InvalidOperationError, match="Unsupported entity and intake mode"):
        intake_service.create_batch(
            "default",
            {
                "workflow_key": "education_video_problems_generation",
                "source_kind": "direct_ids",
                "entity": "unknown_entity",
                "knowledge_point_ids": ["Q1"],
                "knowledge_codes": [],
            },
        )


def test_job_intake_requires_at_least_one_value(intake_service):
    with pytest.raises(InvalidOperationError, match="At least one knowledge_point_id"):
        intake_service.create_batch(
            "default",
            {
                "workflow_key": "education_video_problems_generation",
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": [],
                "knowledge_codes": [],
            },
        )


def test_job_intake_dedups_across_batches_without_full_row_load(job_db, settings, monkeypatch):
    _create_workspace_with_revision(job_db, settings)
    service = JobIntakeService(job_db, settings)

    def fail_list_jobs(*args, **kwargs):
        raise AssertionError("intake dedup must not materialize full job rows")

    monkeypatch.setattr(job_db, "list_jobs", fail_list_jobs)

    first = service.create_batch(
        "default",
        {
            "workflow_key": "education_video_problems_generation",
            "source_kind": "direct_ids",
            "entity": "question",
            "knowledge_point_ids": ["Q1", "Q2"],
        },
    )
    second = service.create_batch(
        "default",
        {
            "workflow_key": "education_video_problems_generation",
            "source_kind": "direct_ids",
            "entity": "question",
            "knowledge_point_ids": ["Q2", "Q3"],
        },
    )

    assert first["created_count"] == 2
    assert second["created_count"] == 1
    assert [job["source_id"] for job in second["jobs"]] == ["Q3"]


def test_list_job_dedup_keys_returns_only_key_columns(job_db, settings):
    _create_workspace_with_revision(job_db, settings)
    service = JobIntakeService(job_db, settings)
    service.create_batch(
        "default",
        {
            "workflow_key": "education_video_problems_generation",
            "source_kind": "direct_ids",
            "entity": "question",
            "knowledge_point_ids": ["Q1", "Q2"],
        },
    )

    keys = job_db.list_job_dedup_keys("default", "education_video_problems_generation")

    assert keys == {("question", "Q1"), ("question", "Q2")}


def test_job_intake_dedups_candidates_across_chunk_boundaries(job_db, settings, monkeypatch):
    from dataclasses import replace

    from server.app.services.job_intake_registry import RESOLVERS
    from server.app.services.job_intake_resolution import candidate

    _create_workspace_with_revision(job_db, settings)
    service = JobIntakeService(job_db, settings)
    monkeypatch.setattr(job_intake_chunks, "INTAKE_RESOLUTION_CHUNK_SIZE", 2)

    def fake_expand(entity, input_values, source_kind):
        # Cross-chunk dedup is exercised through a resolver that expands input
        # values into overlapping ids (one shared id per chunk).
        return [
            candidate(entity, f"Q-{code}", f"Question {code}", source_kind, code)
            for code in input_values
        ] + [candidate(entity, "Q-shared", "Shared", source_kind, input_values[0])]

    spec = RESOLVERS[("question", "direct_ids")]
    monkeypatch.setitem(RESOLVERS, ("question", "direct_ids"), replace(spec, handler=fake_expand))

    result = service.create_batch(
        "default",
        {
            "workflow_key": "education_video_problems_generation",
            "source_kind": "direct_ids",
            "entity": "question",
            "knowledge_point_ids": ["K1", "K2", "K3", "K4", "K5"],
        },
    )

    source_ids = [job["source_id"] for job in result["jobs"]]
    assert result["created_count"] == 6
    assert sorted(source_ids) == ["Q-K1", "Q-K2", "Q-K3", "Q-K4", "Q-K5", "Q-shared"]


def test_job_intake_handles_large_batch_across_default_chunks(job_db, settings):
    _create_workspace_with_revision(job_db, settings)
    service = JobIntakeService(job_db, settings)
    question_ids = [f"Q{i:04d}" for i in range(1200)]

    result = service.create_batch(
        "default",
        {
            "workflow_key": "education_video_problems_generation",
            "source_kind": "direct_ids",
            "entity": "question",
            "knowledge_point_ids": question_ids,
        },
    )

    assert result["created_count"] == 1200
    assert len({job["id"] for job in result["jobs"]}) == 1200
    # #467 A3：1200 条跨 1000 行 chunk 边界，全量落库（DB 真值，非响应回读）。
    with job_db.connect() as conn:
        n = conn.execute(
            "select count(*) as n from jobs where run_id=%s", (result["batch"]["id"],)
        ).fetchone()
    assert int(n["n"]) == 1200


def test_job_intake_freezes_node_code_versions(job_db, settings):
    """Intake snapshots published custom code versions into the batch payload."""
    from server.app.services.node_codes import NodeCodeService

    workspace = _create_workspace_with_revision(job_db, settings)
    codes = NodeCodeService(job_db.dsn_identity)
    codes.save_draft(
        workspace["id"],
        "education_video_problems_generation",
        "intake_knowledge_points",
        "def run(job, job_dir, runtime):\n    return None\n",
        "user:u1",
    )
    codes.publish(workspace["id"], "education_video_problems_generation", "intake_knowledge_points")
    service = JobIntakeService(job_db, settings)

    result = service.create_batch(
        "default",
        {
            "workflow_key": "education_video_problems_generation",
            "source_kind": "direct_ids",
            "entity": "question",
            "knowledge_point_ids": ["Q1"],
        },
    )

    batch = job_db.get_run(str(result["jobs"][0]["batch_id"]))
    import json

    pins = json.loads(batch["frozen_pins_json"])["node_code_versions"]
    # Workspace initialization published factory v1; this user publish is v2.
    assert pins["intake_knowledge_points"]["version"] == 2
    assert len(pins["intake_knowledge_points"]["code_hash"]) == 64
    # Agent-routed nodes are not code-pinned.
    assert "write_script" not in pins


def test_job_intake_freezes_workspace_factory_seed_pins(job_db, settings):
    """The demo workflow's workspace factory-seeded node codes are pinned;
    post-#115 the intake pins are an
    audit record and the quality-replay pin source (ordinary jobs dispatch
    the latest published code); agent nodes are never pinned."""
    _create_workspace_with_revision(job_db, settings)
    service = JobIntakeService(job_db, settings)

    result = service.create_batch(
        "default",
        {
            "workflow_key": "education_video_problems_generation",
            "source_kind": "direct_ids",
            "entity": "question",
            "knowledge_point_ids": ["Q1"],
        },
    )

    batch = job_db.get_run(str(result["jobs"][0]["batch_id"]))
    import json

    pins = json.loads(batch["frozen_pins_json"])["node_code_versions"]
    assert set(pins) == {"intake_knowledge_points", "publish_content"}
    for pin in pins.values():
        assert pin["version"] == 1
        assert len(pin["code_hash"]) == 64


def test_job_intake_compensates_orphan_run_when_job_creation_fails(job_db, settings, monkeypatch):
    """create_run commits before create_jobs_bulk; a bulk failure must not
    leave an orphaned run row that an identical resubmission would upsert-hit."""
    _create_workspace_with_revision(job_db, settings)
    service = JobIntakeService(job_db, settings)

    def fail_bulk(**kwargs):
        raise RuntimeError("bulk insert boom")

    monkeypatch.setattr(job_db, "create_jobs_bulk", fail_bulk)

    with pytest.raises(RuntimeError, match="bulk insert boom"):
        service.create_batch(
            "default",
            {
                "workflow_key": "education_video_problems_generation",
                "source_kind": "direct_ids",
                "entity": "question",
                "knowledge_point_ids": ["Q1"],
            },
        )

    assert job_db.list_runs("default") == []
