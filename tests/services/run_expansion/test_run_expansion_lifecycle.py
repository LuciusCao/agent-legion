from __future__ import annotations

import hashlib
import json

import pytest

from server.app.jobs.queries.job_filtering import JobListFilter
from server.app.jobs.queries.shared_resources.job_bulk_pins import scoped_job_id
from server.app.services.job_batch_operations import (
    BatchOpsExecutors,
    JobBatchOpsFeeder,
    dispatch_rerun_by_failure,
)
from server.app.services.job_errors import ConflictError, NotFoundError
from server.app.services.job_packages import JobPackageService
from server.app.services.job_service_factory import JobServices
from server.app.services.node_codes import NodeCodeService
from server.app.services.run_batch_feeder import RunBatchFeeder
from server.app.services.run_expansion import PlanningRetryError
from server.app.services.run_item_resolution import resolve_run_items
from server.app.services.workspace_execution_configuration import (
    WorkspaceExecutionConfigurationService,
)
from server.app.workflows.definition import workflow_definition_from_dict
from tests.fakes.storage import FakeObjectStorage
from tests.services.run_expansion.helpers import (
    complete_planning_with_items,
    create_visible_expansion_job,
    drain_feeder,
    expansion_service,
    fail_expansion_node,
    input_sources,
    manifest_item,
    preview_items,
    publish_expansion_workflow,
    seed_failed_expansion_pair,
    seed_share,
    source_rows,
    upload_planning_artifact,
)
from tests.services.shared_resources.helpers import create_bundle, ready_material


def _accept(job_db, settings, storage, *, source="exp-source", target="exp-target"):
    receipt, jobs = seed_share(
        job_db, settings, storage, source_workspace_id=source, target_workspace_id=target
    )
    revision = publish_expansion_workflow(job_db, target)
    service = expansion_service(job_db, settings, storage)
    accepted = service.create_run_async(
        target, workflow_key=target, items=[manifest_item(receipt, jobs)], created_by="user:test"
    )
    assert accepted["batch"]["status"] == "planning"
    batch = job_db.get_run_batch(accepted["run"]["id"])
    return service, receipt, jobs, revision, accepted, batch


def _descriptors(jobs):
    return [
        {"source_job_id": str(job["id"]), "params": {"variant": variant, "ordinal": index}}
        for job in jobs
        for index, variant in enumerate(("v-a", "v-b", "v-c"))
    ]


def _run_jobs(job_db, run_id):
    with job_db.read() as conn:
        rows = conn.execute(
            "select * from jobs where run_id=%s order by source_id", (run_id,)
        ).fetchall()
    return [dict(row) for row in rows]


def test_confirmation_preview_resume_and_immutable_lineage(job_db, settings, monkeypatch) -> None:
    monkeypatch.setattr(settings.executor_runtime.workflows, "custom_nodes_enabled", True)
    storage = FakeObjectStorage()
    service, receipt, jobs, revision, accepted, batch = _accept(job_db, settings, storage)
    run_id = accepted["run"]["id"]
    planning = job_db.get_job(batch["planning_job_id"])
    assert planning["execution_mode"] == "until_node"
    assert planning["target_node_key"] == "prepare"
    assert planning["workflow_revision_id"] == revision["id"]
    assert [row["id"] for row in service.list_runs("exp-target")] == [run_id]

    with pytest.raises(ConflictError):
        preview_items(service, "exp-target", run_id)
    complete_planning_with_items(job_db, settings, batch, _descriptors(jobs))
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    assert feeder.consume_once() is True
    batch = job_db.get_run_batch(run_id)
    assert batch["status"] == "awaiting_confirmation"
    assert batch["items_total"] == 6

    first = preview_items(service, "exp-target", run_id, cursor=0, limit=4)
    second = preview_items(service, "exp-target", run_id, cursor=first["next_cursor"], limit=4)
    assert first["total"] == second["total"] == 6
    assert len(first["items"]) == 4 and len(second["items"]) == 2
    assert second["next_cursor"] is None
    assert [item["position"] for item in first["items"] + second["items"]] == list(range(6))
    assert first["items"][1]["params"] == {"variant": "v-b", "ordinal": 1}

    paused = service.pause_run_batch("exp-target", run_id)
    assert paused["batch"]["status"] == "paused"
    assert (
        service.resume_run_batch("exp-target", run_id)["batch"]["status"] == "awaiting_confirmation"
    )
    assert service.resume_run_batch("exp-target", run_id)["batch"]["status"] == "pending"
    retried = service.create_run_async(
        "exp-target",
        workflow_key="exp-target",
        items=[manifest_item(receipt, jobs)],
        created_by="user:test",
    )
    assert retried["run"]["id"] == run_id and retried["batch"]["status"] == "pending"

    drain_feeder(feeder)
    created = _run_jobs(job_db, run_id)
    assert len(created) == 6
    assert {job["execution_mode"] for job in created} == {"full"}
    assert {job["workflow_revision_id"] for job in created} == {revision["id"]}
    expected_by_job = {
        str(job["id"]): payload
        for job, payload in zip(jobs, (b"first-source", b"second-source"), strict=True)
    }
    seen = set()
    for job in created:
        input_doc = json.loads(job["input_json"])
        lineage = input_sources(service, "exp-target", str(job["id"]))
        assert len(lineage["sources"]) == 1
        source = lineage["sources"][0]
        seen.add((source["source_job_id"], input_doc["params"]["variant"]))
        assert (
            source["source_content_hash"]
            == hashlib.sha256(expected_by_job[source["source_job_id"]]).hexdigest()
        )
        assert source["target_bundle_id"] == input_doc["bundle_id"]
        assert source["target_content_hash"] == source["source_content_hash"]
        assert input_doc["params"]["variant"] not in job["source_id"]
        with job_db.read() as conn:
            material = conn.execute(
                "select storage_key from materials where id=%s", (source["target_material_id"],)
            ).fetchone()
        assert (
            hashlib.sha256(storage.objects[material["storage_key"]]).hexdigest()
            == source["source_content_hash"]
        )
    assert len(seen) == 6

    batch = job_db.get_run_batch(run_id)
    assert batch["status"] == "completed" and batch["jobs_created"] == 6
    with pytest.raises(ConflictError):
        service.resume_run_batch("exp-target", run_id)
    feeder.expansion.ensure_lineage(batch, 0, 6)
    assert len(_run_jobs(job_db, run_id)) == 6


def test_failed_planning_hash_retries_a_new_attempt_with_frozen_revision(
    job_db, settings, monkeypatch
) -> None:
    monkeypatch.setattr(settings.executor_runtime.workflows, "custom_nodes_enabled", True)
    storage = FakeObjectStorage()
    service, receipt, jobs, revision, accepted, batch = _accept(job_db, settings, storage)
    run_id = accepted["run"]["id"]
    planning = job_db.get_job(batch["planning_job_id"])
    upload_planning_artifact(job_db, storage, planning, b"{}", content_hash="0" * 64)
    job_db.pause_job(str(planning["id"]), "target_reached")
    with job_db.write() as conn:
        conn.execute("update jobs set status='paused' where id=%s", (planning["id"],))
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)

    assert feeder.consume_once() is True
    assert job_db.get_run_batch(run_id)["status"] == "failed"
    assert job_db.get_run(run_id)["status"] == "failed"

    codes = NodeCodeService(job_db)
    codes.save_draft(
        "exp-target", "exp-target", "prepare", "def run():\n    return True\n", "user:test"
    )
    codes.publish("exp-target", "exp-target", "prepare")
    retried = service.create_run_async(
        "exp-target",
        workflow_key="exp-target",
        items=[manifest_item(receipt, jobs)],
        created_by="user:test",
    )
    new_batch = job_db.get_run_batch(run_id)
    assert retried["batch"]["status"] == "planning"
    assert new_batch["planning_job_id"] != batch["planning_job_id"]
    new_planning = job_db.get_job(new_batch["planning_job_id"])
    assert new_planning["workflow_revision_id"] == revision["id"]
    assert json.loads(new_planning["frozen_config_json"]) == json.loads(
        planning["frozen_config_json"]
    )
    payload = json.loads(new_batch["target_spec_json"])
    assert payload["planning_attempt"] == 2
    assert payload["workflow_revision_id"] == revision["id"]


def test_planning_artifact_cannot_escape_its_job_prefix(job_db, settings) -> None:
    storage = FakeObjectStorage()
    service, _receipt, jobs, _revision, accepted, batch = _accept(job_db, settings, storage)
    planning = job_db.get_job(batch["planning_job_id"])
    payload = json.dumps(
        {"format": "agent-legion-run-items-v1", "items": [{"source_job_id": str(jobs[0]["id"])}]}
    ).encode()
    upload_planning_artifact(job_db, storage, planning, payload)
    with job_db.write() as conn:
        conn.execute(
            "update job_artifacts set storage_key='jobs/other-workspace/other-job/run_items.json'"
            " where job_id=%s and node_key='prepare' and name='run_items.json'",
            (planning["id"],),
        )
        conn.execute(
            "update jobs set status='paused', execution_paused=1, pause_reason='target_reached'"
            " where id=%s",
            (planning["id"],),
        )
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)

    assert feeder.consume_once() is True
    assert job_db.get_run_batch(accepted["run"]["id"])["status"] == "failed"
    assert _run_jobs(job_db, accepted["run"]["id"]) == []


def test_planning_retry_backoff_and_pause_cas_preserve_operator_intent(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service, _receipt, jobs, _revision, accepted, batch = _accept(job_db, settings, storage)
    run_id = accepted["run"]["id"]
    complete_planning_with_items(job_db, settings, batch, _descriptors(jobs))
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    original = feeder.expansion._read_planning_artifact

    def transient(job, node, name):
        raise PlanningRetryError("temporary storage outage")

    monkeypatch.setattr(feeder.expansion, "_read_planning_artifact", transient)
    assert feeder.consume_once() is False
    paused_batch = job_db.get_run_batch(run_id)
    assert paused_batch["status"] == "planning"
    assert paused_batch["planning_not_before"] is not None
    assert job_db.get_run(run_id)["status"] != "failed"
    with job_db.write() as conn:
        conn.execute(
            "update run_batches set planning_not_before=current_timestamp - interval '1 second' where run_id=%s",
            (run_id,),
        )

    def pause_then_read(job, node, name):
        service.pause_run_batch("exp-target", run_id)
        return original(job, node, name)

    monkeypatch.setattr(feeder.expansion, "_read_planning_artifact", pause_then_read)
    assert feeder.consume_once() is True
    current = job_db.get_run_batch(run_id)
    assert current["status"] == "paused"
    assert json.loads(current["target_spec_json"])["phase"] == "planning"
    assert service.resume_run_batch("exp-target", run_id)["batch"]["status"] == "planning"


def test_blind_accept_retry_preserves_original_run_and_planning_freeze(
    job_db, settings, monkeypatch
) -> None:
    monkeypatch.setattr(settings.executor_runtime.workflows, "custom_nodes_enabled", True)
    storage = FakeObjectStorage()
    service, receipt, jobs, _revision, accepted, batch = _accept(job_db, settings, storage)
    run_id = accepted["run"]["id"]
    codes = NodeCodeService(job_db)
    codes.save_draft(
        "exp-target", "exp-target", "prepare", "def run():\n    return True\n", "user:test"
    )
    codes.publish("exp-target", "exp-target", "prepare")

    retried = service.create_run_async(
        "exp-target",
        workflow_key="exp-target",
        items=[manifest_item(receipt, jobs)],
        created_by="user:test",
    )

    assert retried["run"]["id"] == run_id
    current = job_db.get_run_batch(run_id)
    assert current["planning_job_id"] == batch["planning_job_id"]
    for frozen_run_id in (run_id, batch["planning_run_id"]):
        pins = json.loads(job_db.get_run(frozen_run_id)["frozen_pins_json"])
        assert pins["node_code_versions"]["prepare"]["version"] == 1


def test_tampered_target_material_is_rejected_before_accept(job_db, settings) -> None:
    storage = FakeObjectStorage()
    receipt, jobs = seed_share(
        job_db,
        settings,
        storage,
        source_workspace_id="tampered-source",
        target_workspace_id="tampered-target",
    )
    publish_expansion_workflow(job_db, "tampered-target")
    with job_db.write() as conn:
        target = conn.execute(
            "select target_material_id from package_share_items where share_id=%s"
            " and item_kind='artifact' order by seq limit 1",
            (receipt["id"],),
        ).fetchone()
        conn.execute(
            "update materials set status='failed' where id=%s", (target["target_material_id"],)
        )
    service = expansion_service(job_db, settings, storage)

    with pytest.raises(ConflictError, match="does not match"):
        service.create_run_async(
            "tampered-target",
            workflow_key="tampered-target",
            items=[manifest_item(receipt, jobs)],
            created_by="user:test",
        )
    assert service.list_runs("tampered-target") == []


def test_cross_workspace_manifest_and_unknown_source_job_leave_no_real_jobs(
    job_db, settings
) -> None:
    storage = FakeObjectStorage()
    _service, receipt, jobs, _revision, _accepted, _batch = _accept(job_db, settings, storage)
    job_db.create_workspace("other-target")
    publish_expansion_workflow(job_db, "other-target")
    outsider = expansion_service(job_db, settings, storage)
    with pytest.raises(NotFoundError):
        outsider.create_run_async(
            "other-target",
            workflow_key="other-target",
            items=[manifest_item(receipt, jobs)],
            created_by="user:test",
        )
    assert outsider.list_runs("other-target") == []

    service = expansion_service(job_db, settings, storage)
    batch = job_db.get_run_batch(_accepted["run"]["id"])
    complete_planning_with_items(job_db, settings, batch, [{"source_job_id": "not-in-share"}])
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    assert feeder.consume_once() is True
    assert job_db.get_run_batch(_accepted["run"]["id"])["status"] == "failed"
    assert _run_jobs(job_db, _accepted["run"]["id"]) == []


def _awaiting_one_item_feeder(job_db, settings, storage):
    service, receipt, jobs, _revision, accepted, batch = _accept(job_db, settings, storage)
    run_id = accepted["run"]["id"]
    complete_planning_with_items(
        job_db,
        settings,
        batch,
        [{"source_job_id": str(jobs[0]["id"]), "params": {"variant": "v-a"}}],
    )
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    assert feeder.consume_once() is True
    assert service.resume_run_batch("exp-target", run_id)["batch"]["status"] == "pending"
    return service, receipt, jobs, run_id, feeder


def test_post_commit_lineage_failure_replays_dedup_without_advancing(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service, receipt, jobs, run_id, feeder = _awaiting_one_item_feeder(job_db, settings, storage)
    original = feeder.expansion.ensure_lineage

    def transient(_batch, _start, _end):
        raise RuntimeError("transient lineage DB failure")

    monkeypatch.setattr(feeder.expansion, "ensure_lineage", transient)
    assert feeder.consume_once() is True
    failed = job_db.get_run_batch(run_id)
    assert failed["status"] == "failed"
    assert failed["next_index"] == 0
    assert failed["finished_at"] is not None
    assert job_db.get_run(run_id)["status"] == "failed"
    committed = _run_jobs(job_db, run_id)
    assert len(committed) == 1
    assert source_rows(job_db, committed[0]["id"]) == []

    monkeypatch.setattr(feeder.expansion, "ensure_lineage", original)
    retried = service.create_run_async(
        "exp-target",
        workflow_key="exp-target",
        items=[manifest_item(receipt, jobs)],
        created_by="user:test",
    )
    assert retried["batch"]["status"] == "pending"
    assert retried["batch"]["processed_count"] == 0
    assert feeder.consume_once() is True

    completed = job_db.get_run_batch(run_id)
    assert completed["status"] == "completed"
    assert completed["next_index"] == 1
    assert job_db.get_run(run_id)["status"] == "completed"
    replayed = _run_jobs(job_db, run_id)
    assert [job["id"] for job in replayed] == [committed[0]["id"]]
    lineage = source_rows(job_db, committed[0]["id"])
    assert len(lineage) == 1
    assert lineage[0]["run_id"] == run_id
    assert lineage[0]["item_index"] == 0


def test_deterministic_lineage_conflict_never_completes_or_advances(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    service, receipt, jobs, run_id, feeder = _awaiting_one_item_feeder(job_db, settings, storage)

    def conflict(_batch, _start, _end):
        raise ConflictError("lineage revalidation conflict")

    monkeypatch.setattr(feeder.expansion, "ensure_lineage", conflict)
    for attempt in range(2):
        if attempt:
            retried = service.create_run_async(
                "exp-target",
                workflow_key="exp-target",
                items=[manifest_item(receipt, jobs)],
                created_by="user:test",
            )
            assert retried["batch"]["status"] == "pending"
        assert feeder.consume_once() is True
        current = job_db.get_run_batch(run_id)
        assert current["status"] == "failed"
        assert current["next_index"] == 0
        assert current["status"] != "completed"
        assert job_db.get_run(run_id)["status"] == "failed"
        assert len(_run_jobs(job_db, run_id)) == 1

    job = _run_jobs(job_db, run_id)[0]
    assert source_rows(job_db, job["id"]) == []
    assert feeder.consume_once() is False


def test_legacy_expanded_items_without_title_use_the_same_fallback(job_db, settings) -> None:
    storage = FakeObjectStorage()
    service, _receipt, jobs, _revision, accepted, batch = _accept(job_db, settings, storage)
    run_id = accepted["run"]["id"]
    complete_planning_with_items(
        job_db,
        settings,
        batch,
        [{"source_job_id": str(jobs[0]["id"]), "params": {"variant": "legacy"}}],
    )
    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    assert feeder.consume_once() is True
    current = job_db.get_run_batch(run_id)
    with job_db.write() as conn:
        payload = json.loads(str(current["target_spec_json"]))
        for item in payload["expanded_items"]:
            item.pop("title", None)
        conn.execute(
            "update run_batches set target_spec_json=%s where run_id=%s",
            (json.dumps(payload, ensure_ascii=False), run_id),
        )

    preview = preview_items(service, "exp-target", run_id)
    expected = {
        item["position"]: f"{item['source_job_id'][-12:]} · item {item['position'] + 1}"
        for item in preview["items"]
    }
    service.resume_run_batch("exp-target", run_id)
    drain_feeder(feeder)

    actual = {}
    for job in _run_jobs(job_db, run_id):
        lineage = input_sources(service, "exp-target", str(job["id"]))
        actual[int(lineage["item_index"])] = job["title"]
    assert actual == expected
    assert all("handoff~" not in title for title in actual.values())


class _CreationEvents:
    def __init__(self) -> None:
        self.job_ids = []

    def record_jobs_created(self, workspace_id, job_ids) -> None:
        self.job_ids.extend(str(job_id) for job_id in job_ids)


def test_mixed_items_keep_local_order_with_nonzero_start_index(
    job_db, settings, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    workspace_id = "mixed-order-target"
    job_db.create_workspace(workspace_id)
    service = expansion_service(job_db, settings, storage)
    revision = publish_expansion_workflow(job_db, workspace_id)
    definition = workflow_definition_from_dict(json.loads(str(revision["definition_json"])))
    material_id = ready_material(
        service.materials_service, storage, workspace_id, b"material-one", "material-one.txt"
    )
    bundle_zero = create_bundle(
        service.materials_service, storage, workspace_id, [(b"bundle-zero", "bundle-zero.txt")]
    )
    bundle_two = create_bundle(
        service.materials_service, storage, workspace_id, [(b"bundle-two", "bundle-two.txt")]
    )
    with job_db.write() as conn:
        conn.execute(
            "insert into external_connections(key, type, display_name, config_json, enabled)"
            " values ('mixed-ref', 'test', 'Mixed ref', '{}', 1)"
        )
    chunk = [
        {"type": "bundle", "bundle_id": bundle_zero},
        {"type": "material", "material_id": material_id},
        {"type": "bundle", "bundle_id": bundle_two},
        {"type": "ref", "connection_key": "mixed-ref", "external_id": "e3"},
    ]

    initial = resolve_run_items(job_db, workspace_id, chunk, start_index=0)
    continued = resolve_run_items(job_db, workspace_id, chunk, start_index=500)
    assert continued == initial
    assert [candidate["title"] for candidate in continued] == [
        "shared-source-bundle",
        "material-one.txt",
        "shared-source-bundle",
        "e3",
    ]

    run = job_db.create_run(workspace_id, "items", {"mixed": "order"}, workspace_id=workspace_id)
    batch = {"workspace_id": workspace_id, "run_id": run["id"], "created_by": "user:test"}
    events = _CreationEvents()
    feeder = RunBatchFeeder(
        job_db, settings, job_event_buffer=events, materials_service=service.materials_service
    )
    monkeypatch.setattr(
        "server.app.services.run_batch_feeder.notify_schedulable_work", lambda: None
    )
    feeder._create_chunk_jobs(
        batch,
        {"items": chunk, "node_config": {}, "resource_pins_hash": ""},
        definition,
        revision,
        chunk,
        start_index=500,
    )

    expected_ids = [
        scoped_job_id(workspace_id, workspace_id, str(candidate["entity_id"]), "")
        for candidate in continued
    ]
    assert events.job_ids == expected_ids
    created = {str(job["id"]): job for job in _run_jobs(job_db, run["id"])}
    ordered = [created[job_id] for job_id in events.job_ids]
    assert [json.loads(job["input_json"]) for job in ordered] == [
        candidate["input"] for candidate in continued
    ]
    assert [job["source_id"] for job in ordered] == [
        candidate["entity_id"] for candidate in continued
    ]
    assert [job["title"] for job in ordered] == [candidate["title"] for candidate in continued]


def _batch_ops_feeder(job_db, settings) -> JobBatchOpsFeeder:
    services = JobServices(
        job_db,
        settings,
        WorkspaceExecutionConfigurationService(job_db, settings),
        None,
        None,
    )
    return JobBatchOpsFeeder(
        job_db,
        settings,
        BatchOpsExecutors(
            rerun=services.rerun,
            deletion=services.deletion,
            execution=services.execution,
            pause=services.pause,
            upgrade=services.workflow_upgrade,
            packages=JobPackageService(job_db, settings),
            approvals=services.approvals,
        ),
    )


def _assert_failed_generation_zero(job_db, *jobs) -> None:
    for job in jobs:
        current = job_db.get_job(str(job["id"]))
        assert current["status"] == "failed"
        assert current["execution_generation"] == 0


@pytest.mark.parametrize("selection_kind", ["planning_ids", "planning_filter", "mixed_ids"])
def test_async_failure_selection_never_expands_explicit_empty_or_freezes_planning(
    job_db, settings, monkeypatch, selection_kind
) -> None:
    monkeypatch.setattr(
        "server.app.services.job_batch_operations.service.BATCH_OPS_ASYNC_THRESHOLD", 0
    )
    pair = seed_failed_expansion_pair(
        job_db,
        settings,
        FakeObjectStorage(),
        source_workspace_id="r4-async-source",
        target_workspace_id="r4-async-target",
    )
    planning = pair["planning"]
    ordinary = pair["ordinary"]
    job_ids = {
        "planning_ids": [planning["id"]],
        "planning_filter": [],
        "mixed_ids": [planning["id"], ordinary["id"]],
    }[selection_kind]
    job_filter = (
        JobListFilter(run_id=str(planning["run_id"]))
        if selection_kind == "planning_filter"
        else None
    )

    ids, operation = dispatch_rerun_by_failure(
        job_db,
        "r4-async-target",
        category="technical",
        strategy="rerun_self",
        from_node_key=None,
        job_ids=job_ids,
        job_filter=job_filter,
        exclude_ids=(),
        created_by="user:test",
    )

    if selection_kind != "mixed_ids":
        assert ids == []
        assert operation is None
        _assert_failed_generation_zero(job_db, planning, ordinary)
        return

    assert ids == [ordinary["id"]]
    assert operation is not None
    assert planning["id"] not in str(operation["target_spec_json"])
    feeder = _batch_ops_feeder(job_db, settings)
    for _ in range(20):
        if not feeder.consume_once():
            break
    results = job_db.list_job_batch_operation_results_page(str(operation["id"]), limit=100)
    assert [row["job_id"] for row in results] == [ordinary["id"]]
    assert json.loads(str(results[0]["payload_json"]))["status"] == "succeeded"
    assert job_db.get_job(ordinary["id"])["status"] == "queued"
    assert job_db.get_job(ordinary["id"])["execution_generation"] == 1
    _assert_failed_generation_zero(job_db, planning)


def test_failure_stream_initial_and_continuation_pages_exclude_planning(
    job_db, settings, monkeypatch
) -> None:
    monkeypatch.setattr(
        "server.app.services.job_batch_operations.service.BATCH_OPS_ASYNC_THRESHOLD", 0
    )
    monkeypatch.setattr(
        "server.app.services.job_batch_operations.feeder.JOB_BATCH_OPS_CHUNK_SIZE", 1
    )
    pair = seed_failed_expansion_pair(
        job_db,
        settings,
        FakeObjectStorage(),
        source_workspace_id="r4-stream-source",
        target_workspace_id="r4-stream-target",
    )
    second = create_visible_expansion_job(
        job_db, "r4-stream-target", pair["revision"], "ordinary-failed-second"
    )
    fail_expansion_node(job_db, second, "consume", "ordinary second failure")
    planning = pair["planning"]
    expected = {pair["ordinary"]["id"], second["id"]}

    ids, operation = dispatch_rerun_by_failure(
        job_db,
        "r4-stream-target",
        category="technical",
        strategy="rerun_self",
        from_node_key=None,
        job_ids=[],
        job_filter=None,
        exclude_ids=(),
        created_by="user:test",
    )
    assert operation is not None
    assert len(ids) == 1
    assert set(ids) <= expected
    assert planning["id"] not in ids
    assert planning["id"] not in str(operation["target_spec_json"])

    feeder = _batch_ops_feeder(job_db, settings)
    assert feeder.consume_once() is True
    continued = job_db.get_job_batch_operation(str(operation["id"]))
    assert planning["id"] not in str(continued["target_spec_json"])
    for _ in range(20):
        if not feeder.consume_once():
            break
    results = job_db.list_job_batch_operation_results_page(str(operation["id"]), limit=100)
    assert {str(row["job_id"]) for row in results} == expected
    assert all(str(row["job_id"]) != planning["id"] for row in results)
